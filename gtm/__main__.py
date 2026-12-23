"""Run the workbench, verify its audit chain, or bring in a finished Clay table."""

import argparse
import os
from pathlib import Path

from waitress import serve

from gtm.app import create_app
from gtm.config import Settings
from gtm.gate import Queue


def database() -> Path:
    return Path(os.getenv("GTM_DATA_DIR", ".demo")) / "queue.sqlite3"


def verify(expected_head: str | None) -> int:
    path = database()
    if not path.exists():
        print(f"No audit database at {path}")
        return 2
    report = Queue.verify_file(path)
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
    args = parser.parse_args(argv)
    if args.command == "import-clay":
        plan_id = Queue(database(), Settings.from_env()).propose_clay_import(args.file)
        print(f"Plan #{plan_id} saved. Review and approve it in the dashboard")
        return 0
    if args.command == "verify":
        return verify(args.head)
    serve(create_app(), host=os.getenv("GTM_HOST", "127.0.0.1"), port=5000, threads=4)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
