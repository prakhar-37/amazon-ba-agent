# Data

No source data is stored or copied here. v2 reads v1's database in place:

    C:\ba-agent\data\amazon.duckdb

`derived.duckdb` appears here after running the pipelines (see `..\CLAUDE.md`). It holds sentiment,
complaint clusters and monthly aggregates, with review keys but no review text. It is gitignored.

Paths are resolved in `mcp_servers\common\db.py`; `DUCKDB_PATH` and `DERIVED_DB_PATH` override them.
Servers open both files read-only.
