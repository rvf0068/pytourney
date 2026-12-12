"""XBoard game execution for round-robin tournaments."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

from .config import EngineConfig, TournamentConfig

_RESULT_RE = re.compile(r'^\[Result\s+"(1-0|0-1|1/2-1/2|\*)"\]\s*$', re.MULTILINE)


def build_xboard_command(
    config: TournamentConfig,
    white: EngineConfig,
    black: EngineConfig,
    pgn_path: Path,
    *,
    armageddon: bool = False,
) -> list[str]:
    """Build an argv-safe XBoard command for one engine game."""
    command = [
        config.xboard,
        "-xexit", "-mg", "1",
        "-tc", str(config.minutes),
        "-inc", str(config.increment),
        "-sgf", str(pgn_path),
        "-fcp", white.xboard_command,
        "-scp", black.xboard_command,
    ]
    if config.moves_per_session:
        command.extend(["-mps", str(config.moves_per_session)])
    if white.working_directory:
        command.extend(["-fd", white.working_directory])
    if black.working_directory:
        command.extend(["-sd", black.working_directory])
    if white.protocol == "uci":
        command.append("-fUCI")
    if black.protocol == "uci":
        command.append("-sUCI")
    command.extend(config.xboard_args)
    if armageddon:
        # XBoard's first engine is White and its second engine is Black.
        # Mode 1 keeps White at the nominal clock while dividing Black's time.
        command.extend([
            "-firstTimeOdds", "1",
            "-secondTimeOdds", f"{config.armageddon_black_time_odds:g}",
            "-timeOddsMode", "1",
        ])
    return command


def read_pgn_result(path: str | Path) -> str | None:
    """Return a valid PGN Result tag, or None for missing/incomplete PGN."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _RESULT_RE.search(text)
    return match.group(1) if match else None


def run_xboard_game(
    config: TournamentConfig,
    white: EngineConfig,
    black: EngineConfig,
    pgn_path: Path,
    log_path: Path,
    *,
    armageddon: bool = False,
) -> tuple[int, str | None]:
    """Run one XBoard-managed game and return (exit code, PGN result)."""
    pgn_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    pgn_path.unlink(missing_ok=True)
    command = build_xboard_command(
        config, white, black, pgn_path, armageddon=armageddon
    )
    with log_path.open("w", encoding="utf-8") as log_file:
        log_file.write("Command: " + shlex.join(command) + "\n\n")
        log_file.flush()
        try:
            process = subprocess.Popen(
                command,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                text=True,
            )
        except OSError as exc:
            log_file.write(f"\nCould not start XBoard: {exc}\n")
            return 127, None
        try:
            return_code = process.wait()
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
    return return_code, read_pgn_result(pgn_path)
