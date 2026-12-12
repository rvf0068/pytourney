import json
import pytest

from pytourney.cli import main
from pytourney.config import TournamentConfig
from pytourney.knockout import generate_knockout_pairings, match_winner
from pytourney.models import GameResult, Player, TournamentFormat
from pytourney.storage import TournamentStore


def test_seeded_bracket_and_power_of_two_validation(tmp_path):
    pairings = generate_knockout_pairings(["a", "b", "c", "d", "e", "f", "g", "h"])
    assert [(p.player1_id, p.player2_id) for p in pairings] == [
        ("a", "h"), ("d", "e"), ("b", "g"), ("c", "f")
    ]
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({
        "id": "bad", "name": "Bad", "format": "knockout",
        "engines": [{"id": str(i), "name": str(i), "executable": "/bin/true"}
                    for i in range(3)]
    }))
    with pytest.raises(ValueError, match="power-of-two"):
        TournamentConfig.from_file(path)


def test_match_winner_ignores_draws_and_counts_wins():
    games = [
        {"status": "completed", "result": "1/2-1/2", "white_id": "a", "black_id": "b"},
        {"status": "completed", "result": "1-0", "white_id": "a", "black_id": "b"},
        {"status": "completed", "result": "0-1", "white_id": "b", "black_id": "a"},
    ]
    assert match_winner(games, "a", "b") == "a"


def test_knockout_auto_advances_and_plays_sudden_death(tmp_path, monkeypatch, capsys):
    config = tmp_path / "knockout.json"
    database = tmp_path / "knockout.sqlite3"
    data = {
        "id": "ko", "name": "Knockout test", "format": "knockout",
        "games_per_pairing": 2,
        "engines": [{"id": p, "name": p.upper(), "executable": "/bin/true"}
                    for p in "abcd"],
    }
    config.write_text(json.dumps(data))
    assert main([str(database), "create", str(config)]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert len(store.knockout_matches("ko", 1)) == 2
        assert len(store.games("ko")) == 4

    calls = []
    def fake_game(_config, white, black, pgn, _log):
        calls.append((white.id, black.id, pgn.name))
        # First match draws twice, then player1 wins sudden death.
        if len(calls) <= 2:
            return 0, "1/2-1/2"
        if len(calls) == 4:
            return 0, "0-1"
        return 0, "1-0"
    monkeypatch.setattr("pytourney.cli.run_xboard_game", fake_game)

    assert main([str(database), "run", "ko", "--max-games", "5"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert len(store.knockout_match_games("ko", 1, 1)) == 3
        assert store.knockout_matches("ko", 1)[0]["status"] == "completed"
        assert len(store.knockout_matches("ko", 2)) == 1
        assert len(store.games("ko",)) == 7
    assert "Generated knockout round 2: 1 match(es)." in capsys.readouterr().out
    assert main([str(database), "run", "ko"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        final = store.knockout_matches("ko", 2)[0]
        assert final["status"] == "completed"
        assert store.tournament("ko")["status"] == "finished"



def test_armageddon_draw_advances_black():
    games = [
        {
            "status": "completed",
            "result": "1/2-1/2",
            "white_id": "a" if game_no % 2 else "b",
            "black_id": "b" if game_no % 2 else "a",
            "game_no": game_no,
        }
        for game_no in range(1, 8)
    ]
    assert match_winner(games, "a", "b") is None
    assert match_winner(games, "a", "b", armageddon_after_games=6) == games[-1]["black_id"]


def test_knockout_armageddon_after_six_draws(tmp_path, monkeypatch, capsys):
    config = tmp_path / "armageddon.json"
    database = tmp_path / "armageddon.sqlite3"
    data = {
        "id": "armageddon",
        "name": "Armageddon test",
        "format": "knockout",
        "games_per_pairing": 2,
        "engines": [
            {"id": player, "name": player.upper(), "executable": "/bin/true"}
            for player in ("a", "b")
        ],
    }
    config.write_text(json.dumps(data))
    assert main([str(database), "create", str(config)]) == 0

    # Force the color toss to swap the normal game-7 colors.
    monkeypatch.setattr("pytourney.storage.random.choice", lambda _options: True)
    calls = []

    def fake_game(_config, white, black, _pgn, _log, *, armageddon=False):
        calls.append((white.id, black.id, armageddon))
        return 0, "1/2-1/2"

    monkeypatch.setattr("pytourney.cli.run_xboard_game", fake_game)
    assert main([str(database), "run", "armageddon"]) == 0

    assert len(calls) == 7
    assert calls[:6] == [
        ("a", "b", False), ("b", "a", False),
        ("a", "b", False), ("b", "a", False),
        ("a", "b", False), ("b", "a", False),
    ]
    assert calls[6] == ("b", "a", True)

    with TournamentStore(database) as store:
        store.initialize()
        games = store.knockout_match_games("armageddon", 1, 1)
        match = store.knockout_matches("armageddon", 1)[0]
        assert len(games) == 7
        assert games[-1]["white_id"] == "b"
        assert games[-1]["black_id"] == "a"
        assert match["winner_id"] == "a"
        assert match["status"] == "completed"
        assert store.tournament("armageddon")["status"] == "finished"

    output = capsys.readouterr().out
    assert "scheduled Armageddon game 7" in output
    assert "Armageddon (game 7)" in output




def test_armageddon_time_odds_rejects_unrepresentably_large_integer(tmp_path):
    config = tmp_path / "invalid-armageddon-odds.json"
    data = {
        "id": "invalid-odds",
        "name": "Invalid Armageddon odds",
        "format": "knockout",
        "armageddon": {"black_time_odds": 10**1000},
        "engines": [
            {"id": player, "name": player.upper(), "executable": "/bin/true"}
            for player in ("a", "b")
        ],
    }
    config.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="armageddon.black_time_odds"):
        TournamentConfig.from_file(config)


def test_knockout_armageddon_after_four_sudden_death_games_for_one_game_match(
    tmp_path, monkeypatch, capsys
):
    config = tmp_path / "armageddon-one-game.json"
    database = tmp_path / "armageddon-one-game.sqlite3"
    data = {
        "id": "armageddon-one",
        "name": "One-game match Armageddon test",
        "format": "knockout",
        "games_per_pairing": 1,
        "engines": [
            {"id": player, "name": player.upper(), "executable": "/bin/true"}
            for player in ("a", "b")
        ],
    }
    config.write_text(json.dumps(data))
    assert main([str(database), "create", str(config)]) == 0

    monkeypatch.setattr("pytourney.storage.random.choice", lambda _options: True)
    calls = []

    def fake_game(_config, white, black, _pgn, _log, *, armageddon=False):
        calls.append((white.id, black.id, armageddon))
        return 0, "1/2-1/2"

    monkeypatch.setattr("pytourney.cli.run_xboard_game", fake_game)
    assert main([str(database), "run", "armageddon-one"]) == 0

    # One base game plus four sudden-death games, followed by Armageddon.
    assert len(calls) == 6
    assert calls[:5] == [
        ("a", "b", False),
        ("b", "a", False),
        ("a", "b", False),
        ("b", "a", False),
        ("a", "b", False),
    ]
    assert calls[5] == ("a", "b", True)

    with TournamentStore(database) as store:
        store.initialize()
        games = store.knockout_match_games("armageddon-one", 1, 1)
        match = store.knockout_matches("armageddon-one", 1)[0]
        assert len(games) == 6
        assert games[-1]["game_no"] == 6
        assert games[-1]["white_id"] == "a"
        assert games[-1]["black_id"] == "b"
        assert match["winner_id"] == "b"  # Black wins a drawn Armageddon game.
        assert match["status"] == "completed"
        assert store.tournament("armageddon-one")["status"] == "finished"

    output = capsys.readouterr().out
    assert "scheduled Armageddon game 6" in output
    assert "Armageddon (game 6)" in output


def test_knockout_migration_v3_preserves_existing_tournaments(tmp_path):
    import sqlite3
    database = tmp_path / "migration.sqlite3"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE schema_info(version INTEGER NOT NULL);
            INSERT INTO schema_info VALUES (3);
            CREATE TABLE tournaments(
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                format TEXT NOT NULL CHECK(format IN ('round_robin','swiss')),
                rounds INTEGER, status TEXT NOT NULL, config_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE players(tournament_id TEXT REFERENCES tournaments(id),
                player_id TEXT, name TEXT, seed INTEGER);
            CREATE TABLE games(id INTEGER PRIMARY KEY, tournament_id TEXT REFERENCES tournaments(id),
                round_no INTEGER, board_no INTEGER, white_id TEXT, black_id TEXT, status TEXT,
                result TEXT, termination TEXT, pgn_path TEXT, stdout_path TEXT, stderr_path TEXT,
                started_at TEXT, finished_at TEXT, float_type TEXT, violations_json TEXT DEFAULT '[]');
            CREATE TABLE byes(id INTEGER PRIMARY KEY, tournament_id TEXT REFERENCES tournaments(id),
                round_no INTEGER, board_no INTEGER, player_id TEXT, bye_type TEXT, points REAL,
                float_type TEXT, violations_json TEXT DEFAULT '[]');
            INSERT INTO tournaments(id,name,format,rounds,status) VALUES ('old','Old','round_robin',NULL,'created');
        """)
    with TournamentStore(database) as store:
        store.initialize()
        assert store.schema_version() == 4
        assert store.tournament("old")["format"] == "round_robin"
        assert "match_no" in {r["name"] for r in store.db.execute("PRAGMA table_info(games)")}
        store.create_tournament("ko", "KO", TournamentFormat.KNOCKOUT,
            [Player("a","A"),Player("b","B")], config={"format":"knockout"},
            initial_knockout_pairings=generate_knockout_pairings(["a","b"]), games_per_match=1)
        assert len(store.games("ko")) == 1


def test_knockout_status_reports_round_and_match_progress(tmp_path, capsys):
    config = tmp_path / "knockout-status.json"
    database = tmp_path / "knockout-status.sqlite3"
    data = {
        "id": "ko-status", "name": "Knockout status", "format": "knockout",
        "engines": [
            {"id": player, "name": player, "executable": "/bin/true"}
            for player in ("a", "b")
        ],
    }
    config.write_text(json.dumps(data))
    assert main([str(database), "create", str(config)]) == 0
    assert main([str(database), "status", "ko-status"]) == 0
    output = capsys.readouterr().out
    assert "Rounds: 1/1" in output
    assert "matches decided=0/1" in output


def test_storage_rejects_malformed_initial_knockout_bracket_atomically(tmp_path):
    from pytourney.knockout import KnockoutPairing

    with TournamentStore(tmp_path / "invalid-bracket.sqlite3") as store:
        store.initialize()
        players = [Player("a", "A"), Player("b", "B"), Player("c", "C"), Player("d", "D")]
        with pytest.raises(ValueError, match="unknown player"):
            store.create_tournament(
                "bad", "Bad bracket", TournamentFormat.KNOCKOUT, players,
                initial_knockout_pairings=[
                    KnockoutPairing(1, "a", "missing"),
                    KnockoutPairing(2, "b", "c"),
                ],
            )
        assert store.tournaments() == []
        assert store.players("bad") == []
        assert store.games("bad") == []
        assert store.db.execute(
            "SELECT COUNT(*) FROM knockout_matches WHERE tournament_id='bad'"
        ).fetchone()[0] == 0
