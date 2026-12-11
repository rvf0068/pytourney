from pathlib import Path

import pytest

from pytourney.models import (
    GameResult,
    Player,
    TournamentFormat,
    TournamentStatus,
)
from pytourney.storage import TournamentStore


def make_store(tmp_path: Path) -> TournamentStore:
    store = TournamentStore(tmp_path / "test.sqlite3")
    store.__enter__()
    store.initialize()
    return store


def test_create_tournament_and_standings(tmp_path):
    with make_store(tmp_path) as store:
        store.create_tournament(
            "t1",
            "Test",
            TournamentFormat.SWISS,
            [Player("a", "Alpha"), Player("b", "Beta")],
            rounds=1,
        )
        game_id = store.add_game("t1", 1, 1, "a", "b")
        store.complete_game(game_id, GameResult("a", "b", "1-0", "mate"))

        table = store.standings("t1")
        assert table[0]["name"] == "Alpha"
        assert table[0]["points"] == 1.0
        assert table[1]["points"] == 0.0


def test_incomplete_game_does_not_count(tmp_path):
    with make_store(tmp_path) as store:
        store.create_tournament(
            "t1",
            "Test",
            TournamentFormat.SWISS,
            [Player("a", "Alpha"), Player("b", "Beta")],
            rounds=1,
        )
        game_id = store.add_game("t1", 1, 1, "a", "b")
        store.mark_game_running(game_id)
        store.mark_interrupted(game_id)

        assert all(row["played"] == 0 for row in store.standings("t1"))
        assert store.interrupted_games("t1") == [game_id]


def test_invalid_result_rejected(tmp_path):
    with make_store(tmp_path) as store:
        store.create_tournament(
            "t1",
            "Test",
            TournamentFormat.SWISS,
            [Player("a", "Alpha"), Player("b", "Beta")],
            rounds=1,
        )
        game_id = store.add_game("t1", 1, 1, "a", "b")
        with pytest.raises(ValueError):
            store.complete_game(game_id, GameResult("a", "b", "2-0"))


def test_duplicate_pairings_for_same_board_rejected(tmp_path):
    with make_store(tmp_path) as store:
        store.create_tournament(
            "t1",
            "Test",
            TournamentFormat.SWISS,
            [Player("a", "Alpha"), Player("b", "Beta")],
            rounds=1,
        )
        store.add_game("t1", 1, 1, "a", "b")
        with pytest.raises(Exception):
            store.add_game("t1", 1, 1, "b", "a")


def test_status_change(tmp_path):
    with make_store(tmp_path) as store:
        store.create_tournament(
            "t1",
            "Test",
            TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        store.set_tournament_status("t1", TournamentStatus.PAUSED)
        row = store.db.execute(
            "SELECT status FROM tournaments WHERE id='t1'"
        ).fetchone()
        assert row["status"] == "paused"
