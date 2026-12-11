from pytourney.models import GameResult, Player, TournamentFormat
from pytourney.reports import format_crosstable
from pytourney.storage import TournamentStore


def _complete_game(store, tournament_id, round_no, board_no, white, black, result):
    game_id = store.add_game(tournament_id, round_no, board_no, white, black)
    store.mark_game_running(
        game_id, pgn_path="game.pgn", stdout_path="game.log", stderr_path="game.log"
    )
    store.complete_game(game_id, GameResult(white, black, result))


def test_swiss_crosstable_shows_opponent_color_and_result_by_round(tmp_path):
    with TournamentStore(tmp_path / "swiss-crosstable.sqlite3") as store:
        store.initialize()
        players = [
            Player("a", "Alpha"),
            Player("b", "Beta"),
            Player("c", "Gamma"),
            Player("d", "Delta"),
        ]
        store.create_tournament(
            "swiss", "Swiss crosstable", TournamentFormat.SWISS,
            players, rounds=2,
        )
        _complete_game(store, "swiss", 1, 1, "a", "b", "1/2-1/2")
        _complete_game(store, "swiss", 1, 2, "c", "d", "1-0")
        _complete_game(store, "swiss", 2, 1, "c", "a", "0-1")
        _complete_game(store, "swiss", 2, 2, "b", "d", "1/2-1/2")

        report = format_crosstable(store, "swiss")
        rows = [
            line for line in report.splitlines()
            if line.lstrip().startswith(("1  Alpha", "2  Beta", "3  Gamma", "4  Delta"))
        ]
        assert len(rows) == 4
        assert "1.Rd" in report.splitlines()[0]
        assert "2.Rd" in report.splitlines()[0]
        assert "2w½" in rows[0] and "3b1" in rows[0]
        assert "1b½" in rows[1] and "4w½" in rows[1]
        assert "4w1" in rows[2] and "1w0" in rows[2]
        assert "3b0" in rows[3] and "2b½" in rows[3]
        assert "½ denotes a draw" in report
        assert all("0.5" not in row.split()[2:4] for row in rows)


def test_round_robin_crosstable_uses_half_symbol_for_draws(tmp_path):
    with TournamentStore(tmp_path / "rr-draw.sqlite3") as store:
        store.initialize()
        store.create_tournament(
            "rr", "Round robin draw", TournamentFormat.ROUND_ROBIN,
            [Player("a", "Alpha"), Player("b", "Beta")],
        )
        _complete_game(store, "rr", 1, 1, "a", "b", "1/2-1/2")

        report = format_crosstable(store, "rr")
        rows = [
            line for line in report.splitlines()
            if line.lstrip().startswith(("1  Alpha", "2  Beta"))
        ]
        assert len(rows) == 2
        assert "½" in rows[0].split()[3]
        assert "½" in rows[1].split()[2]
        assert all("0.5" not in row.split()[2:4] for row in rows)
