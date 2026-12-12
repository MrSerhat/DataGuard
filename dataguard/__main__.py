"""Run DataGuard against an explicitly configured PostgreSQL database."""

import argparse
import json
import os
from pathlib import Path

import psycopg

from dataguard.contract import read_input
from dataguard.scenarios import benchmark, demo
from dataguard.store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    ingest = commands.add_parser("ingest")
    ingest.add_argument("source", type=Path)
    ingest.add_argument("--batch-id", required=True)
    commands.add_parser("status")
    examples = commands.add_parser("demo")
    examples.add_argument("--output", type=Path)
    measure = commands.add_parser("benchmark")
    measure.add_argument("--rows", type=int, default=500)
    measure.add_argument("--repeats", type=int, default=3)
    measure.add_argument("--output", type=Path)
    args = parser.parse_args()
    dsn = os.environ.get("DATAGUARD_DSN")
    if not dsn:
        parser.error("Set DATAGUARD_DSN before connecting to PostgreSQL")
    try:
        if args.command == "init":
            Store(dsn).initialize()
            return
        if args.command == "ingest":
            result = Store(dsn).ingest(args.batch_id, read_input(args.source))
        elif args.command == "status":
            result = Store(dsn).status()
        elif args.command == "demo":
            result = demo(dsn)
        else:
            if not 10 <= args.rows <= 5000 or not 1 <= args.repeats <= 8:
                measure.error("Use 10–5000 rows and 1–8 repetitions")
            result = benchmark(dsn, args.rows, args.repeats)
        payload = json.dumps(result, indent=2) + "\n"
        if output := getattr(args, "output", None):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(payload, encoding="utf-8")
        print(payload, end="")
    except (OSError, ValueError, RuntimeError, psycopg.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
