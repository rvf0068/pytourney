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


def test_schema_v1_migrates_to_v4(tmp_path):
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
        assert store.schema_version() == 4
        columns = {row["name"] for row in store.db.execute("PRAGMA table_info(tournaments)")}
        game_columns = {row["name"] for row in store.db.execute("PRAGMA table_info(games)")}
        assert "config_json" in columns
        assert {"float_type", "violations_json"} <= game_columns
        assert store.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='byes'"
        ).fetchone() is not None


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



def test_replace_tournament_is_atomic_if_schedule_insert_fails(tmp_path):
    database = tmp_path / "atomic.sqlite3"
    with TournamentStore(database) as store:
        store.initialize()
        players = [Player("a", "Alpha"), Player("b", "Beta")]
        store.create_tournament(
            "t1", "Original", TournamentFormat.ROUND_ROBIN, players,
            config={"revision": "original"},
            schedule=[ScheduledGame(1, 1, "a", "b")],
        )
        original_games = store.games("t1")

        invalid_schedule = [
            ScheduledGame(1, 1, "a", "b"),
            ScheduledGame(1, 1, "b", "a"),
        ]
        with pytest.raises(sqlite3.IntegrityError):
            store.create_tournament(
                "t1", "Replacement", TournamentFormat.ROUND_ROBIN, players,
                config={"revision": "replacement"},
                schedule=invalid_schedule, replace_existing=True,
            )

        saved = store.tournament("t1")
        assert saved["name"] == "Original"
        assert saved["config"] == {"revision": "original"}
        assert store.games("t1") == original_games


def test_requeue_failed_games_rejects_unknown_tournament(tmp_path):
    with TournamentStore(tmp_path / "retry-unknown.sqlite3") as store:
        store.initialize()
        with pytest.raises(KeyError, match="unknown tournament"):
            store.requeue_failed_games("missing")


def test_unfinished_result_is_not_a_valid_completed_result(tmp_path):
    with TournamentStore(tmp_path / "unfinished.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "t1", "Unfinished", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        game_id = store.add_game("t1", 1, 1, "a", "b")
        store.mark_game_running(
            game_id, pgn_path="game.pgn", stdout_path="game.log", stderr_path="game.log"
        )
        with pytest.raises(ValueError, match="invalid chess result"):
            store.complete_game(game_id, GameResult("a", "b", "*"))
        assert store.games("t1")[0]["status"] == "running"



def test_standings_use_sonneborn_berger_to_break_points_ties(tmp_path):
    with TournamentStore(tmp_path / "sonneborn.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "t1", "Sonneborn-Berger", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta"),
             Player("c", "Gamma"), Player("d", "Delta")],
        )
        results = [
            ("a", "b", "1-0"), ("a", "b", "1-0"),
            ("b", "c", "1-0"), ("b", "c", "1-0"),
            ("c", "d", "1-0"), ("c", "d", "1-0"),
            ("a", "d", "1-0"), ("a", "d", "1-0"),
        ]
        for round_no, (white, black, result) in enumerate(results, start=1):
            game_id = store.add_game("t1", round_no, 1, white, black)
            store.mark_game_running(
                game_id, pgn_path="game.pgn", stdout_path="game.log", stderr_path="game.log"
            )
            store.complete_game(game_id, GameResult(white, black, result))

        standings = store.standings("t1")
        assert [(row["player_id"], row["points"]) for row in standings] == [
            ("a", 4.0), ("b", 2.0), ("c", 2.0), ("d", 0.0)
        ]
        assert standings[1]["sonneborn_berger"] == 4.0
        assert standings[2]["sonneborn_berger"] == 0.0


def test_database_lists_multiple_tournaments(tmp_path):
    with TournamentStore(tmp_path / "multiple.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "one", "First", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        store.create_tournament(
            "two", "Second", TournamentFormat.ROUND_ROBIN,
            [Player("x", "X-ray"), Player("y", "Yankee")],
        )
        assert [row["id"] for row in store.tournaments()] == ["one", "two"]



def test_swiss_round_persists_allocated_bye_and_adds_points(tmp_path):
    from pytourney.swiss import generate_swiss_pairings

    players = [Player(f"p{i}", f"Player {i}") for i in range(1, 6)]
    with TournamentStore(tmp_path / "swiss.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "swiss", "Swiss", TournamentFormat.SWISS, players,
            rounds=3, config={"bye_value": 0.75},
        )
        pairings = generate_swiss_pairings(
            store.players("swiss"), store.games("swiss"), store.byes("swiss"),
            round_number=1, total_rounds=3, bye_value=0.75,
        )
        store.add_swiss_round("swiss", 1, pairings, bye_value=0.75)

        byes = store.byes("swiss")
        assert len(byes) == 1
        assert byes[0]["bye_type"] == "U"
        assert byes[0]["points"] == 0.75
        bye_standing = next(
            row for row in store.standings("swiss") if row["player_id"] == byes[0]["player_id"]
        )
        assert bye_standing["points"] == 0.75
        assert bye_standing["played"] == 0
        assert bye_standing["byes"] == 1
        assert not store.swiss_round_complete("swiss", 1)

        for game in store.games("swiss"):
            store.mark_game_running(
                game["id"], pgn_path="game.pgn",
                stdout_path="game.log", stderr_path="game.log",
            )
            store.complete_game(
                game["id"], GameResult(game["white_id"], game["black_id"], "1-0")
            )
        assert store.swiss_round_complete("swiss", 1)
        assert store.latest_swiss_round("swiss") == 1


def test_swiss_rounds_must_be_added_in_order_and_only_after_completion(tmp_path):
    from pytourney.swiss import generate_swiss_pairings

    players = [Player(f"p{i}", f"Player {i}") for i in range(1, 5)]
    with TournamentStore(tmp_path / "swiss-order.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "swiss", "Swiss", TournamentFormat.SWISS, players, rounds=2,
        )
        round_one = generate_swiss_pairings(
            store.players("swiss"), [], [], round_number=1, total_rounds=2,
        )
        store.add_swiss_round("swiss", 1, round_one)
        round_two = generate_swiss_pairings(
            store.players("swiss"), store.games("swiss"), store.byes("swiss"),
            round_number=2, total_rounds=2,
        )
        with pytest.raises(ValueError, match="previous round is complete"):
            store.add_swiss_round("swiss", 2, round_two)
        with pytest.raises(ValueError, match="exceeds"):
            store.add_swiss_round("swiss", 3, round_two)



@pytest.mark.parametrize("bye_value", [float("nan"), float("inf"), float("-inf")])
def test_swiss_storage_rejects_non_finite_bye_values(tmp_path, bye_value):
    from pytourney.swiss import generate_swiss_pairings

    players = [Player(f"p{i}", f"Player {i}") for i in range(1, 6)]
    with TournamentStore(tmp_path / f"non-finite-{str(bye_value)}.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "swiss", "Swiss", TournamentFormat.SWISS, players, rounds=2,
        )
        pairings = generate_swiss_pairings(
            store.players("swiss"), [], [], round_number=1, total_rounds=2,
        )
        with pytest.raises(ValueError, match="finite nonnegative"):
            store.add_swiss_round("swiss", 1, pairings, bye_value=bye_value)
        assert store.games("swiss") == []
        assert store.byes("swiss") == []


def test_initial_swiss_round_is_inserted_atomically(tmp_path):
    from pytourney.swiss import generate_swiss_pairings

    players = [Player(f"p{i}", f"Player {i}") for i in range(1, 6)]
    with TournamentStore(tmp_path / "initial-atomic.sqlite3") as store:
        store.initialize()
        pairings = generate_swiss_pairings(
            [
                {"player_id": player.id, "name": player.name, "seed": seed}
                for seed, player in enumerate(players, start=1)
            ],
            [], [], round_number=1, total_rounds=3, bye_value=0.75,
        )
        store.db.execute(
            """CREATE TRIGGER reject_initial_bye BEFORE INSERT ON byes
               BEGIN SELECT RAISE(ABORT, 'forced bye insert failure'); END"""
        )
        with pytest.raises(sqlite3.IntegrityError, match="forced bye insert failure"):
            store.create_tournament(
                "swiss", "Swiss", TournamentFormat.SWISS, players,
                rounds=3, config={"bye_value": 0.75},
                initial_swiss_pairings=pairings, bye_value=0.75,
            )
        assert store.tournaments() == []
        assert store.db.execute(
            "SELECT COUNT(*) FROM players WHERE tournament_id='swiss'"
        ).fetchone()[0] == 0
        assert store.games("swiss") == []
        assert store.byes("swiss") == []
