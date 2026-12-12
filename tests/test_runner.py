from pytourney.config import EngineConfig, TournamentConfig
from pytourney.runner import build_xboard_command, read_pgn_result, run_xboard_game


def test_build_xboard_command_preserves_engine_settings(tmp_path):
    config = TournamentConfig(
        id="test", name="Test", engines=(), xboard="/usr/bin/xboard",
        xboard_args=("-autoFlag",), minutes=3, increment=2, moves_per_session=40,
    )
    white = EngineConfig(
        "w", "White", "/games/white engine", ("--hash", "64"), str(tmp_path), "uci"
    )
    black = EngineConfig("b", "Black", "/games/black", (), None, "xboard")
    command = build_xboard_command(config, white, black, tmp_path / "game.pgn")
    assert command[0] == "/usr/bin/xboard"
    assert command[command.index("-fcp") + 1] == "'/games/white engine' --hash 64"
    assert command[command.index("-fd") + 1] == str(tmp_path)
    assert "-fUCI" in command and "-sUCI" not in command
    assert command[-1] == "-autoFlag"



def test_build_xboard_command_uses_armageddon_time_odds(tmp_path):
    config = TournamentConfig(
        id="test", name="Test", engines=(), xboard="/usr/bin/xboard",
        minutes=1, increment=0, armageddon_black_time_odds=2.0,
    )
    white = EngineConfig("w", "White", "/games/white")
    black = EngineConfig("b", "Black", "/games/black")
    command = build_xboard_command(
        config, white, black, tmp_path / "armageddon.pgn", armageddon=True
    )
    assert command[command.index("-firstTimeOdds") + 1] == "1"
    assert command[command.index("-secondTimeOdds") + 1] == "2"
    assert command[command.index("-timeOddsMode") + 1] == "1"


def test_read_pgn_result(tmp_path):
    pgn = tmp_path / "game.pgn"
    pgn.write_text('[Event "test"]\n[Result "1/2-1/2"]\n\n*\n', encoding="utf-8")
    assert read_pgn_result(pgn) == "1/2-1/2"
    pgn.write_text('[Event "unfinished"]\n', encoding="utf-8")
    assert read_pgn_result(pgn) is None
    assert read_pgn_result(tmp_path / "missing.pgn") is None


def test_run_xboard_game_with_fake_executable(tmp_path):
    fake = tmp_path / "fake-xboard"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "pgn = pathlib.Path(args[args.index('-sgf') + 1])\n"
        "pgn.write_text('[Result \\\"1-0\\\"]\\n', encoding='utf-8')\n"
        "print('fake XBoard ran')\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    config = TournamentConfig("smoke", "Smoke", (), xboard=str(fake))
    engine_a = EngineConfig("a", "Alpha", "/bin/true")
    engine_b = EngineConfig("b", "Beta", "/bin/true")
    pgn = tmp_path / "out" / "game.pgn"
    log = tmp_path / "out" / "game.log"
    return_code, result = run_xboard_game(config, engine_a, engine_b, pgn, log)
    assert return_code == 0
    assert result == "1-0"
    assert "fake XBoard ran" in log.read_text(encoding="utf-8")
