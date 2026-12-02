"""The shared connection helper: finds the database and cannot write or read other files."""
import duckdb
import pytest

from mcp_servers.common import db

pytestmark = pytest.mark.skipif(not db.db_path().is_file(), reason="DuckDB file not available")


def test_reads_expected_tables():
    with db.connect() as con:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert {"products", "reviews"} <= tables


def test_writes_are_rejected():
    with db.connect() as con, pytest.raises(duckdb.Error):
        con.execute("CREATE TABLE should_not_exist (x INTEGER)")


def test_local_files_cannot_be_read(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("DUMMY", encoding="utf-8")
    with db.connect() as con, pytest.raises(duckdb.PermissionException):
        con.execute(f"SELECT content FROM read_text('{secret.as_posix()}')").fetchall()


def test_external_access_cannot_be_reenabled():
    with db.connect() as con, pytest.raises(duckdb.Error):
        con.execute("SET enable_external_access = true")


def test_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "missing.duckdb"))
    with pytest.raises(FileNotFoundError), db.connect():
        pass


def test_empty_env_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("DUCKDB_PATH", "")
    assert db.db_path() == db.DEFAULT_DB_PATH
