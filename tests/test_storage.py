import sqlite3

import pytest

from pytourney.models import GameResult, Player, TournamentFormat
from pytourney.round_robin import ScheduledGame
from pytourney.storage import TournamentStore


def test_interrupted_games_do_not_count_until_completed(tmp_path):
    with TournamentStore(tmp_path / "state.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "t1", "State test", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        game_id = store.add_game("t1", 1, 1, "a", "b")
        store.mark_game_running(
            game_id, pgn_path="game.pgn", stdout_path="game.log", stderr_path="game.log"
        )
        store.mark_game_interrupted(game_id, "test interruption")
        assert all(row["played"] == 0 for row in store.standings("t1"))
        assert store.next_game("t1")["id"] == game_id
        store.mark_game_running(
            game_id, pgn_path="game.pgn", stdout_path="game.log", stderr_path="game.log"
        )
        store.complete_game(game_id, GameResult("a", "b", "1-0", "mate", "game.pgn"))
        assert store.standings("t1")[0]["points"] == 1.0


def test_schema_v1_migrates_to_v2(tmp_path):
    database = tmp_path / "old.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE schema_info(version INTEGER NOT NULL)")
        connection.execute("INSERT INTO schema_info VALUES (1)")
        connection.execute("""CREATE TABLE tournaments (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, format TEXT NOT NULL,
            rounds INTEGER, status TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    with TournamentStore(database) as store:
        store.initialize()
        assert store.schema_version() == 2
        columns = {row["name"] for row in store.db.execute("PRAGMA table_info(tournaments)")}
        assert "config_json" in columns


def test_only_running_games_can_be_completed(tmp_path):
    with TournamentStore(tmp_path / "strict.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "t1", "Strict", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        game_id = store.add_game("t1", 1, 1, "a", "b")
        with pytest.raises(RuntimeError):
            store.complete_game(game_id, GameResult("a", "b", "1-0"))


def test_schedule_rejects_unknown_players(tmp_path):
    with TournamentStore(tmp_path / "players.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "t1", "Players", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        with pytest.raises(ValueError):
            store.add_schedule("t1", [ScheduledGame(1, 1, "a", "missing")])


def test_crosstable_can_be_read_from_second_connection(tmp_path):
    database = tmp_path / "concurrent.sqlite3"
    with TournamentStore(database) as writer:
        writer.initialize()
        writer.create_tournament(
            "t1", "Concurrent read", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        game_id = writer.add_game("t1", 1, 1, "a", "b")
        writer.mark_game_running(
            game_id, pgn_path="game.pgn", stdout_path="game.log", stderr_path="game.log"
        )
        writer.complete_game(game_id, GameResult("a", "b", "1-0"))
        with TournamentStore(database) as reader:
            reader.initialize()
            assert {row["points"] for row in reader.standings("t1")} == {0.0, 1.0}
            assert reader.crosstable_data("t1")[1][("a", "b")] == 1.0



def test_database_path_is_canonicalized_for_runner_lock(tmp_path):
    relative_spelling = tmp_path / "." / "state.sqlite3"
    canonical_spelling = tmp_path / "state.sqlite3"
    with TournamentStore(relative_spelling) as first:
        first.initialize()
        with TournamentStore(canonical_spelling) as second:
            second.initialize()
            assert first.path == second.path
            assert first.path.is_absolute()
