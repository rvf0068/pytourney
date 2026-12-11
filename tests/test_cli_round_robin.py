import json

import pytest

from pytourney.cli import main
from pytourney.models import GameResult, Player, TournamentFormat
from pytourney.storage import TournamentStore


def _config(path, tournament_id="tiny", games_per_pairing=1):
    data = {
        "id": tournament_id,
        "name": "Tiny test",
        "format": "round_robin",
        "games_per_pairing": games_per_pairing,
        "engines": [
            {"id": "a", "name": "Alpha", "executable": "/bin/true"},
            {"id": "b", "name": "Beta", "executable": "/bin/true"},
            {"id": "c", "name": "Gamma", "executable": "/bin/true"},
        ],
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def test_create_and_crosstable(tmp_path, capsys):
    config = tmp_path / "tiny.json"
    database = tmp_path / "tiny.sqlite3"
    _config(config)
    assert main(["--database", str(database), "create", str(config)]) == 0
    assert "3 engines" in capsys.readouterr().out
    assert main(["--database", str(database), "crosstable", "tiny"]) == 0
    report = capsys.readouterr().out
    assert all(name in report for name in ("Alpha", "Beta", "Gamma"))
    with TournamentStore(database) as store:
        store.initialize()
        assert len(store.games("tiny")) == 3


def test_tournament_resumes_without_replaying_completed_games(tmp_path, monkeypatch):
    config_path = tmp_path / "resume.json"
    database = tmp_path / "resume.sqlite3"
    _config(config_path, "resume", games_per_pairing=2)
    assert main(["--database", str(database), "create", str(config_path)]) == 0

    def fake_game(_config, _white, _black, _pgn, log):
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("fake XBoard run", encoding="utf-8")
        return 0, "1-0"

    monkeypatch.setattr("pytourney.cli.run_xboard_game", fake_game)
    assert main(["--database", str(database), "run", "resume", "--max-games", "1"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert [g["status"] for g in store.games("resume")] == [
            "completed", "scheduled", "scheduled", "scheduled", "scheduled", "scheduled"
        ]
        assert store.tournament("resume")["status"] == "paused"

    assert main(["--database", str(database), "run", "resume"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert {g["status"] for g in store.games("resume")} == {"completed"}
        assert store.tournament("resume")["status"] == "finished"


def test_failed_game_requires_explicit_retry(tmp_path, monkeypatch):
    config_path = tmp_path / "failed.json"
    database = tmp_path / "failed.sqlite3"
    _config(config_path, "failed", games_per_pairing=1)
    assert main(["--database", str(database), "create", str(config_path)]) == 0
    monkeypatch.setattr("pytourney.cli.run_xboard_game", lambda *_args: (127, None))
    assert main(["--database", str(database), "run", "failed"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert store.tournament("failed")["status"] == "paused"
        assert store.games("failed")[0]["status"] == "failed"
        assert store.games("failed")[1]["status"] == "scheduled"

    # A later run must not skip the failed game and continue with later pairings.
    calls = []
    def should_not_run(*_args):
        calls.append(True)
        return 0, "1-0"
    monkeypatch.setattr("pytourney.cli.run_xboard_game", should_not_run)
    assert main(["--database", str(database), "run", "failed"]) == 2
    assert calls == []

    assert main(["--database", str(database), "retry-failed", "failed"]) == 0
    monkeypatch.setattr("pytourney.cli.run_xboard_game", lambda *_args: (0, "1-0"))
    assert main(["--database", str(database), "run", "failed"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert store.tournament("failed")["status"] == "finished"
        assert store.games("failed")[0]["status"] == "completed"



def test_failed_game_stops_run_before_attempting_later_games(tmp_path, monkeypatch):
    config_path = tmp_path / "stop-on-failure.json"
    database = tmp_path / "stop-on-failure.sqlite3"
    _config(config_path, "stop-on-failure", games_per_pairing=1)
    assert main(["--database", str(database), "create", str(config_path)]) == 0

    calls = []
    def fail_first(_config, white, black, _pgn, _log):
        calls.append((white.id, black.id))
        return 127, None

    monkeypatch.setattr("pytourney.cli.run_xboard_game", fail_first)
    assert main(["--database", str(database), "run", "stop-on-failure"]) == 0
    assert len(calls) == 1
    with TournamentStore(database) as store:
        store.initialize()
        statuses = [game["status"] for game in store.games("stop-on-failure")]
        assert statuses.count("failed") == 1
        assert statuses.count("scheduled") == 2


def test_reports_reject_unknown_tournament_ids(tmp_path, capsys):
    database = tmp_path / "reports.sqlite3"
    with TournamentStore(database) as store:
        store.initialize()

    assert main(["--database", str(database), "pairings", "missing"]) == 2
    assert "unknown tournament" in capsys.readouterr().err
    assert main(["--database", str(database), "crosstable", "missing"]) == 2
    assert "unknown tournament" in capsys.readouterr().err



def test_retry_failed_rejects_unknown_tournament(tmp_path, capsys):
    database = tmp_path / "unknown-retry.sqlite3"
    with TournamentStore(database) as store:
        store.initialize()

    assert main(["--database", str(database), "retry-failed", "missing"]) == 2
    assert "unknown tournament" in capsys.readouterr().err



def test_positional_database_name_infers_sqlite_extension_and_single_tournament(tmp_path, capsys):
    config = tmp_path / "positional.json"
    database_name = tmp_path / "club-cup"
    _config(config, tournament_id="club-cup")

    assert main([str(database_name), "create", str(config)]) == 0
    database = tmp_path / "club-cup.sqlite3"
    assert database.exists()
    assert main([str(database_name), "status"]) == 0
    assert "Tiny test [club-cup]" in capsys.readouterr().out
    assert main([str(database), "pairings"]) == 0
    pairings = capsys.readouterr().out
    assert "Game 1: Beta - Gamma" in pairings
    assert "R 1" not in pairings
    assert "(White)" not in pairings
    assert "(Black)" not in pairings


def test_database_with_multiple_tournaments_requires_an_id(tmp_path, capsys):
    config_one = tmp_path / "one.json"
    config_two = tmp_path / "two.json"
    database_name = tmp_path / "multiple"
    _config(config_one, tournament_id="one")
    _config(config_two, tournament_id="two")

    assert main([str(database_name), "create", str(config_one)]) == 0
    assert main([str(database_name), "create", str(config_two)]) == 0
    assert main([str(database_name), "status"]) == 2
    error = capsys.readouterr().err
    assert "multiple tournaments" in error
    assert "one" in error and "two" in error
    assert main([str(database_name), "status", "two"]) == 0


def test_legacy_database_option_without_extension_is_supported(tmp_path, capsys):
    config = tmp_path / "legacy.json"
    _config(config, tournament_id="legacy")
    database_name = tmp_path / "legacy-db"
    assert main(["--database", str(database_name), "create", str(config)]) == 0
    assert (tmp_path / "legacy-db.sqlite3").exists()
    assert main(["--database", str(database_name), "status"]) == 0
    assert "Tiny test [legacy]" in capsys.readouterr().out


def test_crosstable_matrix_uses_standings_order_and_shows_sb_for_ties(tmp_path):
    from pytourney.reports import format_crosstable

    database = tmp_path / "ordered.sqlite3"
    with TournamentStore(database) as store:
        store.initialize()
        store.create_tournament(
            "t1", "Ordered", TournamentFormat.ROUND_ROBIN,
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

        report = format_crosstable(store, "t1")
        rows = [line for line in report.splitlines() if line.startswith(("  1  ", "  2  ", "  3  ", "  4  "))]
        assert [line.split()[1] for line in rows] == ["Alpha", "Beta", "Gamma", "Delta"]
        assert "SB" in report.splitlines()[0]
        assert report.index("Beta") < report.index("Gamma")



def test_run_output_numbers_games_consecutively(tmp_path, monkeypatch, capsys):
    config = tmp_path / "numbered.json"
    database = tmp_path / "numbered.sqlite3"
    _config(config, tournament_id="numbered", games_per_pairing=1)
    assert main(["--database", str(database), "create", str(config)]) == 0
    capsys.readouterr()
    monkeypatch.setattr("pytourney.cli.run_xboard_game", lambda *_args: (0, "1-0"))

    assert main(["--database", str(database), "run", "numbered", "--max-games", "2"]) == 0
    output = capsys.readouterr().out
    assert "Game 1: Beta - Gamma" in output
    assert "Game 2: Gamma - Alpha" in output
    assert "Round " not in output


def test_equal_points_and_sonneborn_berger_share_a_rank(tmp_path):
    from pytourney.reports import format_crosstable

    database = tmp_path / "tied.sqlite3"
    with TournamentStore(database) as store:
        store.initialize()
        store.create_tournament(
            "t1", "All tied", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta"), Player("c", "Gamma")],
        )
        report = format_crosstable(store, "t1")
        assert "1=. Alpha" in report
        assert "1=. Beta" in report
        assert "1=. Gamma" in report
        assert "Equal ranks indicate identical points and Sonneborn-Berger scores" in report



def test_swiss_cli_generates_rounds_after_completion_and_resumes(tmp_path, monkeypatch, capsys):
    config = tmp_path / "swiss.json"
    database = tmp_path / "swiss.sqlite3"
    data = {
        "id": "swiss",
        "name": "Swiss test",
        "format": "swiss",
        "rounds": 3,
        "engines": [
            {"id": player, "name": f"Engine {player}", "executable": "/bin/true"}
            for player in ("a", "b", "c", "d")
        ],
    }
    config.write_text(json.dumps(data), encoding="utf-8")

    assert main([str(database), "create", str(config)]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert store.latest_swiss_round("swiss") == 1
        assert len(store.games("swiss")) == 2

    assert main([str(database), "pairings"]) == 0
    assert "Round 1, board" in capsys.readouterr().out

    calls = []
    def fake_game(_config, white, black, _pgn, _log):
        calls.append((white.id, black.id))
        return 0, "1-0"
    monkeypatch.setattr("pytourney.cli.run_xboard_game", fake_game)

    assert main([str(database), "run", "swiss", "--max-games", "2"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert store.latest_swiss_round("swiss") == 2
        assert sum(g["status"] == "completed" for g in store.games("swiss")) == 2
        assert sum(g["status"] == "scheduled" for g in store.games("swiss")) == 2
    assert len(calls) == 2

    assert main([str(database), "run", "swiss"]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert store.latest_swiss_round("swiss") == 3
        assert {g["status"] for g in store.games("swiss")} == {"completed"}
        assert store.tournament("swiss")["status"] == "finished"
    assert len(calls) == 6



def test_swiss_create_pairing_failure_leaves_database_unchanged(tmp_path, monkeypatch):
    config = tmp_path / "failed-pairing.json"
    database = tmp_path / "failed-pairing.sqlite3"
    data = {
        "id": "failed-swiss",
        "name": "Failed Swiss",
        "format": "swiss",
        "rounds": 3,
        "engines": [
            {"id": player, "name": f"Engine {player}", "executable": "/bin/true"}
            for player in ("a", "b", "c", "d", "e")
        ],
    }
    config.write_text(json.dumps(data), encoding="utf-8")

    def fail_pairing(*_args, **_kwargs):
        raise ValueError("synthetic Dutch pairing failure")

    with monkeypatch.context() as patch:
        patch.setattr("pytourney.cli.generate_swiss_pairings", fail_pairing)
        assert main([str(database), "create", str(config)]) == 2

    with TournamentStore(database) as store:
        store.initialize()
        assert store.tournaments() == []
        assert store.players("failed-swiss") == []
        assert store.games("failed-swiss") == []
        assert store.byes("failed-swiss") == []

    # Retrying the exact same config succeeds; failed pairing generation left no
    # reserved tournament ID behind.
    assert main([str(database), "create", str(config)]) == 0
    with TournamentStore(database) as store:
        store.initialize()
        assert store.latest_swiss_round("failed-swiss") == 1


def test_swiss_pairings_display_exact_configured_bye_value(tmp_path, capsys):
    config = tmp_path / "precise-bye.json"
    database = tmp_path / "precise-bye.sqlite3"
    data = {
        "id": "precise-bye",
        "name": "Precise Bye",
        "format": "swiss",
        "rounds": 2,
        "bye_value": 0.75,
        "engines": [
            {"id": f"p{i}", "name": f"Player {i}", "executable": "/bin/true"}
            for i in range(1, 6)
        ],
    }
    config.write_text(json.dumps(data), encoding="utf-8")

    assert main([str(database), "create", str(config)]) == 0
    assert main([str(database), "pairings"]) == 0
    output = capsys.readouterr().out
    assert "0.75 pt" in output
    assert "0.8 pt" not in output
