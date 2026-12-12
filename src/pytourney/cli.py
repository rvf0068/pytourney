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
from .swiss import generate_swiss_pairings
from .knockout import generate_knockout_pairings, match_winner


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
    players = [Player(engine.id, engine.name) for engine in config.engines]
    initial_swiss_pairings = None
    initial_knockout_pairings = None
    if config.format == "knockout":
        initial_knockout_pairings = generate_knockout_pairings([p.id for p in players])
        schedule = []
    elif config.format == "swiss":
        # Run the pairing engine before writing any tournament rows. The store
        # then inserts the tournament, players, games, and byes atomically.
        initial_swiss_pairings = generate_swiss_pairings(
            [
                {"player_id": player.id, "name": player.name, "seed": seed}
                for seed, player in enumerate(players, start=1)
            ],
            [],
            [],
            round_number=1,
            total_rounds=int(config.rounds),
            bye_value=config.bye_value,
        )
        schedule = []
    else:
        schedule = generate_round_robin(
            [engine.id for engine in config.engines],
            games_per_pairing=config.games_per_pairing,
        )
    store.create_tournament(
        config.id,
        config.name,
        TournamentFormat(config.format),
        players,
        rounds=(len(players).bit_length() - 1 if config.format == "knockout" else config.rounds),
        config=raw,
        schedule=schedule,
        replace_existing=replace,
        initial_swiss_pairings=initial_swiss_pairings,
        bye_value=config.bye_value,
        initial_knockout_pairings=initial_knockout_pairings,
        games_per_match=config.games_per_pairing,
    )
    if config.format == "swiss":
        games_count = len(store.games(config.id))
        round_count = config.rounds
    elif config.format == "knockout":
        games_count = len(store.games(config.id))
        round_count = len(players).bit_length() - 1
    else:
        games_count = len(schedule)
        round_count = len({game.round_no for game in schedule})
    print(
        f"Created {config.name!r}: {len(config.engines)} engines, "
        f"{round_count} rounds, {games_count} games scheduled."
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


def _generate_next_swiss_round(
    store: TournamentStore, tournament_id: str, config: TournamentConfig,
) -> bool:
    """Persist the next Dutch round once the previous round is complete."""
    tournament = store.tournament(tournament_id)
    if tournament["format"] != TournamentFormat.SWISS.value:
        return False
    latest = store.latest_swiss_round(tournament_id)
    total_rounds = int(tournament["rounds"])
    if latest >= total_rounds:
        return False
    if latest and not store.swiss_round_complete(tournament_id, latest):
        return False

    round_no = latest + 1
    pairings = generate_swiss_pairings(
        store.players(tournament_id),
        store.games(tournament_id),
        store.byes(tournament_id),
        round_number=round_no,
        total_rounds=total_rounds,
        bye_value=config.bye_value,
    )
    store.add_swiss_round(
        tournament_id, round_no, pairings, bye_value=config.bye_value,
    )
    game_count = sum(not pairing.is_bye for pairing in pairings)
    bye_count = len(pairings) - game_count
    print(
        f"Generated Swiss round {round_no}: {game_count} game(s), "
        f"{bye_count} bye(s)."
    )
    return True


def _advance_knockout(
    store: TournamentStore, tournament_id: str, config: TournamentConfig,
    game: dict,
) -> None:
    round_no, match_no = game["round_no"], game["match_no"]
    match = next(m for m in store.knockout_matches(tournament_id, round_no)
                 if m["match_no"] == match_no)
    games = store.knockout_match_games(tournament_id, round_no, match_no)
    completed = [g for g in games if g["status"] == "completed"]
    if len(completed) < int(match["base_games"]):
        return
    armageddon_after = (
        int(match["base_games"]) + config.armageddon_after_sudden_death_games
        if config.armageddon_enabled else None
    )
    winner = match_winner(
        games, match["player1_id"], match["player2_id"],
        armageddon_after_games=armageddon_after,
    )
    if winner is None:
        next_game_no = len(games) + 1
        is_armageddon = (
            armageddon_after is not None
            and next_game_no == armageddon_after + 1
        )
        store.add_knockout_game(tournament_id, round_no, match_no)
        if is_armageddon:
            print(f"  Match {match_no} tied; scheduled Armageddon game {next_game_no}.")
        else:
            print(f"  Match {match_no} tied; scheduled sudden-death game {next_game_no}.")
        return
    store.set_knockout_match_winner(tournament_id, round_no, match_no, winner)
    winner_name = next(p["name"] for p in store.players(tournament_id)
                       if p["player_id"] == winner)
    print(f"  Match {match_no} won by {winner_name}.")
    if not store.knockout_round_complete(tournament_id, round_no):
        return
    matches = store.knockout_matches(tournament_id, round_no)
    if len(matches) == 1:
        print(f"Knockout champion: {winner_name}.")
        return
    winners = [m["winner_id"] for m in matches]
    store.add_knockout_round(tournament_id, round_no + 1, winners,
                             config.games_per_pairing)
    print(f"Generated knockout round {round_no + 1}: {len(winners) // 2} match(es).")


def _log_has_armageddon_clock_settings(path: Path) -> bool:
    """Whether this game's previous XBoard attempt used Armageddon time odds."""
    try:
        contents = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return "-secondTimeOdds" in contents and "-timeOddsMode" in contents


def _next_game_to_play(
    store: TournamentStore, tournament_id: str, tournament_format: str,
) -> dict | None:
    """Select the next game, saving the highest Swiss boards for last."""
    if tournament_format == TournamentFormat.SWISS.value:
        pending = {"scheduled", "interrupted"}
        # Games are stored in ascending round/board order. Dutch pairings put
        # the strongest score group on board 1, so reverse the board order for
        # play while leaving official board numbers and pairing reports intact.
        return next(
            (
                game for game in reversed(store.games(tournament_id))
                if game["status"] in pending
            ),
            None,
        )
    return store.next_game(tournament_id)


def _run_tournament(store: TournamentStore, tournament_id: str, max_games: int | None) -> int:
    config = _load_saved_config(store, tournament_id)
    tournament = store.tournament(tournament_id)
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
            game = _next_game_to_play(store, tournament_id, tournament["format"])
            if game is None:
                if _generate_next_swiss_round(store, tournament_id, config):
                    continue
                break
            armageddon_game = False
            if (
                tournament["format"] == TournamentFormat.KNOCKOUT.value
                and config.armageddon_enabled
            ):
                match = next(
                    m for m in store.knockout_matches(
                        tournament_id, game["round_no"]
                    )
                    if m["match_no"] == game["match_no"]
                )
                armageddon_after = (
                    int(match["base_games"])
                    + config.armageddon_after_sudden_death_games
                )
                armageddon_game = game["game_no"] == armageddon_after + 1
            if tournament["format"] == TournamentFormat.KNOCKOUT.value:
                stem = (f"round-{game['round_no']:03d}-match-{game['match_no']:03d}"
                        f"-game-{game['game_no']:03d}")
            else:
                stem = f"round-{game['round_no']:03d}-board-{game['board_no']:03d}"
            pgn_path = root / f"{stem}.pgn"
            log_path = root / f"{stem}.log"
            game = store.mark_game_running(
                game["id"], pgn_path=str(pgn_path),
                stdout_path=str(log_path), stderr_path=str(log_path),
                randomize_colors=(
                    armageddon_game
                    and not _log_has_armageddon_clock_settings(log_path)
                ),
            )
            white = engine_map[game["white_id"]]
            black = engine_map[game["black_id"]]
            if tournament["format"] == TournamentFormat.SWISS.value:
                game_label = f"Round {game['round_no']}, board {game['board_no']}"
            elif tournament["format"] == TournamentFormat.KNOCKOUT.value:
                if armageddon_game:
                    game_label = (f"Round {game['round_no']}, match {game['match_no']}, "
                                  f"Armageddon (game {game['game_no']})")
                else:
                    game_label = (f"Round {game['round_no']}, match {game['match_no']}, "
                                  f"game {game['game_no']}")
            else:
                game_label = f"Game {game_numbers[game['id']]}"
            print(f"{game_label}: {white.name} - {black.name}", flush=True)
            try:
                if armageddon_game:
                    return_code, result = run_xboard_game(
                        config, white, black, pgn_path, log_path, armageddon=True
                    )
                else:
                    return_code, result = run_xboard_game(
                        config, white, black, pgn_path, log_path
                    )
            except KeyboardInterrupt:
                store.mark_game_interrupted(game["id"], "stopped by user (Ctrl-C)")
                print("\nStopped. The interrupted game will be replayed on the next run.")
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
                if tournament["format"] == TournamentFormat.SWISS.value:
                    _generate_next_swiss_round(store, tournament_id, config)
                elif tournament["format"] == TournamentFormat.KNOCKOUT.value:
                    _advance_knockout(store, tournament_id, config, game)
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
    if tournament["format"] == TournamentFormat.SWISS.value:
        all_rounds_generated = store.latest_swiss_round(tournament_id) >= int(tournament["rounds"])
    elif tournament["format"] == TournamentFormat.KNOCKOUT.value:
        matches = store.knockout_matches(tournament_id)
        final_round = max((m["round_no"] for m in matches), default=0)
        final_matches = store.knockout_matches(tournament_id, final_round)
        all_rounds_generated = len(final_matches) == 1 and final_matches[0]["status"] == "completed"
    else:
        all_rounds_generated = True
    if pending == 0 and failed == 0 and all_rounds_generated:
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
                bye_count = len(store.byes(tournament_id)) if tournament["format"] == "swiss" else 0
                print(f"{tournament['name']} [{tournament['id']}]: {tournament['status']}")
                print(
                    "Games: "
                    + ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
                )
                if tournament["format"] == "swiss":
                    print(f"Rounds: {store.latest_swiss_round(tournament_id)}/{tournament['rounds']}; byes={bye_count}")
                elif tournament["format"] == "knockout":
                    matches = store.knockout_matches(tournament_id)
                    current_round = max((m["round_no"] for m in matches), default=0)
                    print(
                        f"Rounds: {current_round}/{tournament['rounds']}; "
                        f"matches decided={sum(m['status'] == 'completed' for m in matches)}/{len(matches)}"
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
