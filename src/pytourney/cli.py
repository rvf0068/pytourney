"""Command-line interface for pytourney."""

from __future__ import annotations

import argparse
import fcntl
import json
import sys
from pathlib import Path

from .config import TournamentConfig
from .models import GameResult, Player, TournamentFormat, TournamentStatus
from .reports import format_crosstable, format_pairings
from .round_robin import generate_round_robin
from .runner import run_xboard_game
from .storage import TournamentStore


_COMMANDS = {"init", "create", "status", "pairings", "crosstable", "retry-failed", "run"}
_DEFAULT_DATABASE = Path("tournament.sqlite3")


def _database_path(value: str | Path) -> Path:
    """Treat a bare database name as NAME.sqlite3; preserve explicit suffixes."""
    path = Path(value).expanduser()
    if not path.suffix:
        path = path.with_name(path.name + ".sqlite3")
    return path


def _normalize_argv(argv: list[str] | None) -> list[str]:
    """Accept DATABASE COMMAND before argparse's legacy --database option."""
    values = list(sys.argv[1:] if argv is None else argv)
    if (
        len(values) >= 2
        and not values[0].startswith("-")
        and values[1] in _COMMANDS
    ):
        return ["--database", str(_database_path(values[0])), *values[1:]]
    return values


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pytourney",
        description="Chess-engine tournament manager",
        epilog=(
            "Preferred syntax: pytourney DATABASE COMMAND [TOURNAMENT_ID]. "
            "A database name without a suffix gets .sqlite3 appended. "
            "The older --database DATABASE syntax remains supported."
        ),
    )
    parser.add_argument(
        "--database", type=Path, default=None,
        help="SQLite database (default: tournament.sqlite3; legacy option)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="initialize the database")
    create = sub.add_parser("create", help="create a round-robin tournament from JSON")
    create.add_argument("config", type=Path)
    create.add_argument(
        "--replace", action="store_true",
        help="replace an existing tournament with the same ID",
    )
    for name, help_text in [
        ("status", "show tournament status"),
        ("pairings", "show scheduled games"),
        ("crosstable", "show current crosstable and standings"),
        ("retry-failed", "schedule failed games for another attempt"),
        ("run", "play remaining games using XBoard"),
    ]:
        command = sub.add_parser(name, help=help_text)
        command.add_argument(
            "tournament_id", nargs="?",
            help="tournament ID (omitted when the database contains exactly one)",
        )
        if name == "run":
            command.add_argument(
                "--max-games", type=int, default=None,
                help="stop after this many games (useful for testing)",
            )
    return parser


def _resolve_tournament_id(store: TournamentStore, requested: str | None) -> str:
    if requested is not None:
        store.tournament(requested)
        return requested
    tournaments = store.tournaments()
    if len(tournaments) == 1:
        return str(tournaments[0]["id"])
    if not tournaments:
        raise ValueError("database contains no tournaments; create one first")
    available = ", ".join(
        f"{row['id']} ({row['name']})" for row in tournaments
    )
    raise ValueError(
        "database contains multiple tournaments; specify a tournament ID: "
        + available
    )


def _create_from_config(store: TournamentStore, path: Path, replace: bool) -> None:
    config = TournamentConfig.from_file(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    config_dir = path.expanduser().resolve().parent
    for engine_item in raw["engines"]:
        working_directory = engine_item.get("working_directory")
        if working_directory:
            directory = Path(working_directory).expanduser()
            if not directory.is_absolute():
                directory = config_dir / directory
            engine_item["working_directory"] = str(directory.resolve())
    schedule = generate_round_robin(
        [engine.id for engine in config.engines],
        games_per_pairing=config.games_per_pairing,
    )
    store.create_tournament(
        config.id,
        config.name,
        TournamentFormat.ROUND_ROBIN,
        [Player(engine.id, engine.name) for engine in config.engines],
        config=raw,
        schedule=schedule,
        replace_existing=replace,
    )
    print(
        f"Created {config.name!r}: {len(config.engines)} engines, "
        f"{len({g.round_no for g in schedule})} rounds, {len(schedule)} games."
    )


def _load_saved_config(store: TournamentStore, tournament_id: str) -> TournamentConfig:
    tournament = store.tournament(tournament_id)
    try:
        return _config_from_saved_json(tournament["config"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"saved engine configuration is invalid: {exc}") from exc


def _config_from_saved_json(raw: dict) -> TournamentConfig:
    # Reuse the public JSON parser without requiring the original config file.
    import tempfile
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as handle:
        json.dump(raw, handle)
        temp_path = Path(handle.name)
    try:
        return TournamentConfig.from_file(temp_path)
    finally:
        temp_path.unlink(missing_ok=True)


def _run_tournament(store: TournamentStore, tournament_id: str, max_games: int | None) -> int:
    config = _load_saved_config(store, tournament_id)
    store.tournament(tournament_id)  # Validate the requested tournament exists.
    root = store.path.resolve().parent / f"{tournament_id}.games"
    root.mkdir(parents=True, exist_ok=True)
    engine_map = {engine.id: engine for engine in config.engines}
    recovered = store.recover_running_games(tournament_id)
    if recovered:
        print(f"Recovered {recovered} unfinished game(s); they will be replayed.")

    all_games = store.games(tournament_id)
    failed_games = [game for game in all_games if game["status"] == "failed"]
    if failed_games:
        store.set_tournament_status(tournament_id, TournamentStatus.PAUSED)
        raise RuntimeError(
            f"{len(failed_games)} failed game(s) block this tournament; "
            "inspect their logs and use 'retry-failed' before running again"
        )

    game_numbers = {game["id"]: number for number, game in enumerate(all_games, start=1)}
    completed_this_run = 0
    store.set_tournament_status(tournament_id, TournamentStatus.RUNNING)
    try:
        while max_games is None or completed_this_run < max_games:
            game = store.next_game(tournament_id)
            if game is None:
                break
            white = engine_map[game["white_id"]]
            black = engine_map[game["black_id"]]
            stem = f"round-{game['round_no']:03d}-board-{game['board_no']:03d}"
            pgn_path = root / f"{stem}.pgn"
            log_path = root / f"{stem}.log"
            store.mark_game_running(
                game["id"], pgn_path=str(pgn_path),
                stdout_path=str(log_path), stderr_path=str(log_path),
            )
            print(
                f"Game {game_numbers[game['id']]}: {white.name} - {black.name}",
                flush=True,
            )
            try:
                return_code, result = run_xboard_game(config, white, black, pgn_path, log_path)
            except KeyboardInterrupt:
                store.mark_game_interrupted(game["id"], "stopped by user (Ctrl-C)")
                print("\\nStopped. The interrupted game will be replayed on the next run.")
                store.set_tournament_status(tournament_id, TournamentStatus.PAUSED)
                return 130
            if return_code == 0 and result in {"1-0", "0-1", "1/2-1/2"}:
                store.complete_game(
                    game["id"],
                    GameResult(
                        game["white_id"], game["black_id"], result,
                        termination=f"xboard exit {return_code}", pgn_path=str(pgn_path),
                    ),
                )
                completed_this_run += 1
                print(f"  Result: {result}")
            else:
                store.mark_game_failed(
                    game["id"],
                    f"XBoard exit={return_code}; no decisive/drawn Result tag in {pgn_path}",
                )
                print(
                    f"  Failed: XBoard exit={return_code}; inspect {log_path}",
                    file=sys.stderr,
                )
                # A failed XBoard/engine invocation needs diagnosis before proceeding.
                break
    except Exception:
        store.set_tournament_status(tournament_id, TournamentStatus.PAUSED)
        raise

    pending = sum(
        game["status"] in {"scheduled", "interrupted", "running"}
        for game in store.games(tournament_id)
    )
    failed = sum(game["status"] == "failed" for game in store.games(tournament_id))
    if pending == 0 and failed == 0:
        store.set_tournament_status(tournament_id, TournamentStatus.FINISHED)
        print("Tournament finished.")
    else:
        store.set_tournament_status(tournament_id, TournamentStatus.PAUSED)
        if failed:
            print(
                f"Tournament paused: {failed} failed game(s) need diagnosis. "
                "Use 'retry-failed' after correcting the problem."
            )
        else:
            print(f"Stopped after {completed_this_run} game(s); {pending} game(s) remain.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(_normalize_argv(argv))
    database = _database_path(args.database) if args.database is not None else _DEFAULT_DATABASE
    try:
        with TournamentStore(database) as store:
            if args.command == "init":
                store.initialize()
                print(f"Initialized database {database}")
                return 0
            store.initialize()
            if args.command == "create":
                _create_from_config(store, args.config, args.replace)
                return 0

            tournament_id = _resolve_tournament_id(store, args.tournament_id)
            if args.command == "status":
                tournament = store.tournament(tournament_id)
                counts = {}
                for game in store.games(tournament_id):
                    counts[game["status"]] = counts.get(game["status"], 0) + 1
                print(f"{tournament['name']} [{tournament['id']}]: {tournament['status']}")
                print(
                    "Games: "
                    + ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
                )
            elif args.command == "pairings":
                print(format_pairings(store, tournament_id))
            elif args.command == "crosstable":
                print(format_crosstable(store, tournament_id))
            elif args.command == "retry-failed":
                count = store.requeue_failed_games(tournament_id)
                if count:
                    store.set_tournament_status(tournament_id, TournamentStatus.PAUSED)
                print(f"Requeued {count} failed game(s).")
            elif args.command == "run":
                lock_path = Path(f"{store.path}.run-lock")
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                with lock_path.open("w") as lock_file:
                    try:
                        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError as exc:
                        raise RuntimeError(
                            "another pytourney runner is already active for this database"
                        ) from exc
                    return _run_tournament(store, tournament_id, args.max_games)
        return 0
    except (ValueError, KeyError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
