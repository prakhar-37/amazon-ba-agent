"""The demo cache: finished runs copied to app\\cached_runs\\ so the demo works without a network.

    cd C:\\ba-agent\\v2
    uv run python app\\demo_cache.py <run_id> --name 1-monday-brief

Only successful runs against Anthropic's API are accepted, so the demo never shows scripted test
output as a real result. Local folder paths are replaced with <run>. Logs are not copied.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestrator.main import RUNS_DIR  # noqa: E402

CACHE_DIR = Path(__file__).resolve().parent / "cached_runs"
FILES = ("result.json", "question.txt", "plan.md", "one_pager.md", "trace.jsonl", "judge.json", "eval.json")


def _without_paths(text: str, run_dir: Path) -> str:
    plain = str(run_dir)
    for form in (plain.replace("\\", "\\\\\\\\"), plain.replace("\\", "\\\\"), plain, run_dir.as_posix()):
        text = text.replace(form, "<run>")
    return text


def export(run_dir: Path, name: str | None = None, cache_dir: Path = CACHE_DIR,
           allow_simulated: bool = False) -> Path:
    """Copy one finished run into the cache and return the new folder."""
    run_dir = Path(run_dir).resolve()
    result_path = run_dir / "result.json"
    if not result_path.is_file():
        raise ValueError(f"No finished run in {run_dir}.")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if result.get("status") != "ok":
        raise ValueError(f"Only successful runs are cached; this one is {result.get('status')!r}.")
    if result.get("api_base") != "default" and not allow_simulated:
        raise ValueError("This run did not use Anthropic's API (it is a test run), so it is not cached.")
    name = name or result["run_id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise ValueError("Use letters, digits, '-' and '_' for the name.")
    target = cache_dir / name
    if target.exists():
        raise ValueError(f"{target} already exists. Choose another name.")
    target.mkdir(parents=True)
    for path in [run_dir / f for f in FILES] + sorted(run_dir.glob("*_findings.json")):
        if path.is_file():
            text = _without_paths(path.read_text(encoding="utf-8"), run_dir)
            (target / path.name).write_text(text, encoding="utf-8")
    return target


def main() -> None:
    ap = argparse.ArgumentParser(description="Copy a run into the demo cache")
    ap.add_argument("run", help="run id under runs\\, or a path to a run folder")
    ap.add_argument("--name", help="folder name in the cache; names sort in the demo's list")
    ap.add_argument("--replace", action="store_true", help="overwrite a cached run of the same name")
    args = ap.parse_args()
    run_dir = Path(args.run) if Path(args.run).is_dir() else RUNS_DIR / args.run
    try:
        if args.replace and args.name and (CACHE_DIR / args.name / "result.json").is_file():
            shutil.rmtree(CACHE_DIR / args.name)
        print(f"cached: {export(run_dir, args.name)}")
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
