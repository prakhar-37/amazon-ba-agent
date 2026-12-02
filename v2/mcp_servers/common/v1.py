"""Load v1's query modules in place, so v2 runs v1's SQL exactly as written.

    from mcp_servers.common.v1 import mcauley_tools, project_tools

v1 stays read-only: no bytecode is written into its folder, and the environment variables that
v1's config.py loads from its .env (including the API key) are removed again after import.
"""
import importlib
import os
import sys
from pathlib import Path

V1_DIR = Path(__file__).resolve().parents[3]


def _load():
    env_before = dict(os.environ)
    bytecode_before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.append(str(V1_DIR))  # appended, so v1 files never shadow v2 packages
    try:
        return (importlib.import_module("mcauley_tools"), importlib.import_module("project_tools"))
    finally:
        sys.path.remove(str(V1_DIR))
        sys.dont_write_bytecode = bytecode_before
        for key in set(os.environ) - set(env_before):
            del os.environ[key]


mcauley_tools, project_tools = _load()
