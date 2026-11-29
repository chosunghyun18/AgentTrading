"""ETF 일봉 DB 결정(`settings.etf_db_url`)과 SQLite 읽기 전용 연결(`aibt.etf._engine`).

설계: Obsidian `Projects/work/AgentTrading/task/etf-sqlite-source.md`. 합성 데이터만 쓴다(conftest 가 `.env`·형제 파일 자동 감지를 끊는다).
"""

import sqlite3

import pytest
from sqlalchemy import text

from src.aibt import etf
from src.shared import settings
from tests import aibt_fixtures as fx


@pytest.fixture
def prices_db(tmp_path):
    """MiroFishTrader 스키마의 합성 `prices.db` 경로."""
    p = tmp_path / "mirofish" / "shared" / "prices.db"
    p.parent.mkdir(parents=True)
    fx.etf_like(p)
    return p


def _set(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    settings.reload()


# 결정 순서 -----------------------------------------------------------------------------------------------

def test_nothing_set_and_no_sibling_file_is_empty():
    assert settings.etf_db_url() == ""


def test_sibling_mirofish_file_is_auto_detected_on_local(monkeypatch, prices_db):
    monkeypatch.setattr(settings, "MIROFISH_PRICES_DB", prices_db)
    assert settings.etf_db_url() == f"sqlite:///{prices_db.resolve()}"


def test_explicit_market_db_url_wins_over_auto_detect(monkeypatch, prices_db):
    monkeypatch.setattr(settings, "MIROFISH_PRICES_DB", prices_db)
    _set(monkeypatch, AT_MARKET_DB_URL="mysql+pymysql://u:p@h:3306/market")
    assert settings.etf_db_url() == "mysql+pymysql://u:p@h:3306/market"


def test_etf_url_wins_over_market_db_url(monkeypatch, prices_db):
    _set(monkeypatch, AT_MARKET_DB_URL="mysql+pymysql://u:p@h:3306/market", AT_ETF_DB_URL=str(prices_db))
    assert settings.etf_db_url() == f"sqlite:///{prices_db.resolve()}"


def test_plain_path_with_tilde_and_relative_parts_is_normalized(monkeypatch, prices_db):
    monkeypatch.setenv("HOME", str(prices_db.parents[2]))
    _set(monkeypatch, AT_ETF_DB_URL="~/mirofish/shared/../shared/prices.db")
    assert settings.etf_db_url() == f"sqlite:///{prices_db.resolve()}"


def test_sqlite_url_query_is_dropped(monkeypatch, prices_db):
    """사용자가 준 `?mode=ro`(uri 없이 무시됨) 같은 쿼리는 버리고 읽기 전용은 엔진이 강제한다."""
    _set(monkeypatch, AT_ETF_DB_URL=f"sqlite:///{prices_db}?mode=ro")
    assert settings.etf_db_url() == f"sqlite:///{prices_db.resolve()}"


# 환경·경로 안전 규칙 -----------------------------------------------------------------------------------

@pytest.mark.parametrize("env", ["dev", "prod"])
def test_sqlite_is_local_only(monkeypatch, prices_db, env):
    _set(monkeypatch, AT_ENV=env, AT_ETF_DB_URL=str(prices_db))
    with pytest.raises(ValueError, match="로컬 전용"):
        settings.etf_db_url()


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_auto_detect_is_off_on_servers(monkeypatch, prices_db, env):
    monkeypatch.setattr(settings, "MIROFISH_PRICES_DB", prices_db)
    _set(monkeypatch, AT_ENV=env)
    assert settings.etf_db_url() == ""


def test_server_mysql_rules_still_apply_to_etf_url(monkeypatch):
    _set(monkeypatch, AT_ENV="dev", AT_ETF_DB_URL="mysql+pymysql://u:p@h:3306/market_prod")
    with pytest.raises(ValueError, match="_dev"):
        settings.etf_db_url()


@pytest.mark.parametrize("name", ["a#b", "q?x", "p%20"])
def test_unsafe_characters_in_path_are_rejected(monkeypatch, tmp_path, name):
    _set(monkeypatch, AT_ETF_DB_URL=str(tmp_path / name / "prices.db"))
    with pytest.raises(ValueError, match="쓸 수 없다"):
        settings.etf_db_url()


@pytest.mark.parametrize("url", ["sqlite://", "sqlite:///:memory:"])
def test_memory_db_is_rejected(monkeypatch, url):
    _set(monkeypatch, AT_ETF_DB_URL=url)
    with pytest.raises(ValueError):
        settings.etf_db_url()


def test_directory_is_rejected(monkeypatch, tmp_path):
    _set(monkeypatch, AT_ETF_DB_URL=str(tmp_path))
    with pytest.raises(ValueError, match="폴더"):
        settings.etf_db_url()


# 읽기 전용 연결 ------------------------------------------------------------------------------------------

def test_reads_catalog_and_prices_from_sqlite(monkeypatch, prices_db):
    _set(monkeypatch, AT_ETF_DB_URL=str(prices_db))
    url = settings.etf_db_url()
    cat = etf.catalog(url)
    assert set(cat) == {"QQQ", "QLD", "TQQQ"}
    px = etf.load_prices(url, ["QQQ", "TQQQ"])
    assert list(px.columns) == ["QQQ", "TQQQ"] and len(px) > 100 and px.notna().all().all()


def test_sqlite_connection_cannot_write(monkeypatch, prices_db):
    _set(monkeypatch, AT_ETF_DB_URL=str(prices_db))
    with etf._engine(settings.etf_db_url()).connect() as con:
        with pytest.raises(Exception, match="readonly"):
            con.execute(text("DELETE FROM prices_daily"))
    assert sqlite3.connect(prices_db).execute("SELECT COUNT(*) FROM prices_daily").fetchone()[0] > 0


def test_missing_file_is_not_created(tmp_path):
    missing = tmp_path / "nope" / "prices.db"
    missing.parent.mkdir()
    url = settings.sqlite_url(missing)
    with pytest.raises(Exception):
        etf.catalog(url)
    assert not missing.exists() and etf.data_version(url) == -1


def test_path_with_spaces_and_non_ascii_opens_read_only(tmp_path):
    p = tmp_path / "Obsidian Vault 한글" / "prices.db"
    p.parent.mkdir()
    fx.etf_like(p)
    url = settings.sqlite_url(p)
    assert set(etf.catalog(url)) == {"QQQ", "QLD", "TQQQ"}
    with etf._engine(url).connect() as con, pytest.raises(Exception, match="readonly"):
        con.execute(text("DELETE FROM prices_daily"))


def test_data_version_tracks_file_changes(prices_db):
    url = settings.sqlite_url(prices_db)
    v1 = etf.data_version(url)
    con = sqlite3.connect(prices_db)
    con.execute("UPDATE prices_daily SET adj_close = adj_close WHERE symbol = 'QQQ'")
    con.commit()
    con.close()
    import os
    os.utime(prices_db, ns=(v1 + 10**9, v1 + 10**9))
    assert etf.data_version(url) == v1 + 10**9
    assert etf.data_version("mysql+pymysql://u:p@h:3306/market") == 0


def test_relative_path_is_from_repo_root_not_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _set(monkeypatch, AT_ETF_DB_URL="../MiroFishTrader/shared/prices.db")
    assert settings.etf_db_url() == f"sqlite:///{(settings.ROOT.parent / 'MiroFishTrader/shared/prices.db').resolve()}"
