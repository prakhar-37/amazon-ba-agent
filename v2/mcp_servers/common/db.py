"""DuckDB path config and the only way v2 opens the database.

    with connect() as con:
        con.execute("SELECT ...")

Connections are short-lived, read-only, and have external access disabled: `read_only=True` alone
still lets a SELECT read arbitrary local files (for example through read_text).

numpy and pandas are imported here on purpose. DuckDB imports them lazily on the first
parameterized query, and on Windows that import deadlocks inside a stdio MCP server while another
thread is blocked reading stdin. Every server imports this module before it starts serving.
"""
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import duckdb
import numpy  # noqa: F401 - must load before the stdio loop starts (see above)
import pandas  # noqa: F401

V2_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = V2_DIR.parent / "data" / "amazon.duckdb"
DEFAULT_DERIVED_PATH = V2_DIR / "data" / "derived.duckdb"  # built by pipelines\, gitignored


def _configured(variable: str, default: Path) -> Path:
    raw = os.getenv(variable, "").strip()
    path = Path(raw) if raw else default
    return path if path.is_absolute() else (V2_DIR / path).resolve()


def db_path() -> Path:
    """DUCKDB_PATH if set (relative paths resolve against v2\\), else v1's database."""
    return _configured("DUCKDB_PATH", DEFAULT_DB_PATH)


def derived_path() -> Path:
    """DERIVED_DB_PATH if set, else v2\\data\\derived.duckdb."""
    return _configured("DERIVED_DB_PATH", DEFAULT_DERIVED_PATH)


@contextmanager
def connect_derived(table: str, pipeline: str) -> Iterator[duckdb.DuckDBPyConnection]:
    """Source tables plus the pipeline output as `derived.*`, both read-only.

    The derived file is attached first and external access is disabled afterwards (it cannot be
    re-enabled). Raises FileNotFoundError, worded for an agent, if `table` has not been built.
    """
    core, derived = db_path(), derived_path()
    not_ready = f"server not ready: run pipelines\\{pipeline} to build {table}."
    if not core.is_file():
        raise FileNotFoundError(f"DuckDB file not found: {core}. Set DUCKDB_PATH.")
    if not derived.is_file():
        raise FileNotFoundError(not_ready)
    con = duckdb.connect(str(core), read_only=True)
    try:
        quoted = str(derived).replace("'", "''")
        con.execute(f"ATTACH '{quoted}' AS derived (READ_ONLY)")
        con.execute("SET enable_external_access = false")
        if not con.execute("SELECT 1 FROM information_schema.tables "
                           "WHERE table_catalog = 'derived' AND table_name = ?", [table]).fetchone():
            raise FileNotFoundError(not_ready)
        yield con
    finally:
        con.close()


@contextmanager
def connect() -> Iterator[duckdb.DuckDBPyConnection]:
    path = db_path()
    if not path.is_file():
        raise FileNotFoundError(f"DuckDB file not found: {path}. Set DUCKDB_PATH.")
    con = duckdb.connect(str(path), read_only=True, config={"enable_external_access": False})
    try:
        yield con
    finally:
        con.close()
