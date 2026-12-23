"""Run the workbench, verify its audit chain, import a Clay table, or run the evals."""

import argparse
import os
import sqlite3
from pathlib import Path

from waitress import serve

from gtm import evals
from gtm.app import create_app
from gtm.config import Settings
from gtm.enrichment import read_clay_export
from gtm.gate import Queue


def database() -> Path:
    return Path(os.getenv("GTM_DATA_DIR", ".demo")) / "queue.sqlite3"


def verify(expected_head: str | None) -> int:
    path = database()
    if not path.exists():
        print(f"No audit database at {path}")
        return 2
    try:
        report = Queue.verify_file(path)
    except (sqlite3.Error, TypeError, ValueError) as exc:
        print(f"Cannot verify {path}: {exc}")
        return 2
    if not report["valid"]:
        print(f"BROKEN at audit row {report['broken_at']}")
        return 1
    if expected_head and expected_head != report["head"]:
        print(f"Chain is consistent, but its head is {report['head']}, not {expected_head}")
        return 1
    print(f"OK: {report['events']} events, head {report['head']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai-gtm", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    check = commands.add_parser("verify", help="check the audit hash chain")
    check.add_argument("--head", help="a head hash you saved earlier, outside this machine")
    clay = commands.add_parser("import-clay", help="propose a CSV or JSON Clay export")
    clay.add_argument("file", type=Path)
    score = commands.add_parser("eval", help="run the offline evals")
    score.add_argument("--write", action="store_true", help="update docs/EVALS.md")
    score.add_argument("--check", action="store_true", help="fail if docs/EVALS.md is stale")
    args = parser.parse_args(argv)
    if args.command == "eval":
        return evals.main(args.write, args.check)
    if args.command == "import-clay":
        try:
            records = read_clay_export(args.file)
        except (OSError, KeyError, ValueError) as exc:
            problem = f"missing column {exc}" if isinstance(exc, KeyError) else exc
            print(f"Cannot import {args.file}: {problem}")
            return 2
        plan_id = Queue(database(), Settings.from_env()).propose_clay_import(records)
        print(f"Plan #{plan_id} saved. Review and approve it in the dashboard")
        return 0
    if args.command == "verify":
        return verify(args.head)
    serve(create_app(), host=os.getenv("GTM_HOST", "127.0.0.1"), port=5000, threads=4)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
