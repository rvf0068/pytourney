import json

from pytourney.cli import main
from pytourney.storage import TournamentStore


def test_swiss_round_plays_top_board_last(tmp_path, monkeypatch, capsys):
    config = tmp_path / "swiss-order.json"
    database = tmp_path / "swiss-order.sqlite3"
    data = {
        "id": "swiss-order",
        "name": "Swiss order test",
        "format": "swiss",
        "rounds": 2,
        "engines": [
            {"id": player, "name": f"Engine {player}", "executable": "/bin/true"}
            for player in ("a", "b", "c", "d")
        ],
    }
    config.write_text(json.dumps(data), encoding="utf-8")

    assert main([str(database), "create", str(config)]) == 0
    capsys.readouterr()

    played = []

    def fake_game(_config, white, black, pgn_path, _log_path):
        played.append((pgn_path.name, white.id, black.id))
        return 0, "1-0"

    monkeypatch.setattr("pytourney.cli.run_xboard_game", fake_game)

    # Complete round one and start one game in round two.
    assert main([str(database), "run", "swiss-order", "--max-games", "3"]) == 0
    assert [name for name, _white, _black in played] == [
        "round-001-board-002.pgn",
        "round-001-board-001.pgn",
        "round-002-board-002.pgn",
    ]
    assert main([str(database), "pairings", "swiss-order"]) == 0
    pairings = capsys.readouterr().out
    # Pairing board numbers remain in normal ascending order.
    assert "Round 2, board 1:" in pairings
    assert "Round 2, board 2:" in pairings

