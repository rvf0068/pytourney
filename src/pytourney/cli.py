"""Command-line interface for pytourney."""

from __future__ import annotations

import argparse
from pathlib import Path

from .storage import TournamentStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pytourney",
        description="Manage chess-engine tournaments.",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("tournament.sqlite3"),
        help="SQLite database path (default: tournament.sqlite3)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init", help="initialize the tournament database"
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="allow initialization when the database already exists",
    )

    subparsers.add_parser("check", help="check database access and schema version")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        if args.database.exists() and not args.force:
            parser.error(
                f"{args.database} already exists; use --force only if you "
                "intend to initialize the existing database"
            )
        with TournamentStore(args.database) as store:
            store.initialize()
        print(f"Initialized tournament database: {args.database}")
        return 0

    if args.command == "check":
        with TournamentStore(args.database) as store:
            version = store.schema_version()
        print(f"Database OK (schema version {version}): {args.database}")
        return 0

    parser.error("unknown command")
    return 2
