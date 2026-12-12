"""Loading and validation of JSON tournament configuration files."""

from __future__ import annotations

import json
import math
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import validate_bye_value


@dataclass(frozen=True, slots=True)
class EngineConfig:
    id: str
    name: str
    executable: str
    args: tuple[str, ...] = ()
    working_directory: str | None = None
    protocol: str = "xboard"

    @property
    def command(self) -> list[str]:
        return [self.executable, *self.args]

    @property
    def xboard_command(self) -> str:
        return shlex.join(self.command)


@dataclass(frozen=True, slots=True)
class TournamentConfig:
    id: str
    name: str
    engines: tuple[EngineConfig, ...]
    xboard: str = "xboard"
    xboard_args: tuple[str, ...] = ()
    minutes: int = 5
    increment: int = 0
    moves_per_session: int = 0
    games_per_pairing: int = 2
    format: str = "round_robin"
    rounds: int | None = None
    bye_value: float = 1.0
    armageddon_enabled: bool = True
    armageddon_after_sudden_death_games: int = 4
    armageddon_black_time_odds: float = 2.0

    @classmethod
    def from_file(cls, path: str | Path) -> "TournamentConfig":
        config_path = Path(path).expanduser().resolve()
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read configuration {config_path}: {exc}") from exc
        if not isinstance(raw, dict):
            raise ValueError("configuration root must be a JSON object")
        tournament_format = raw.get("format", "round_robin")
        if not isinstance(tournament_format, str) or tournament_format not in {"round_robin", "swiss", "knockout"}:
            raise ValueError("format must be 'round_robin', 'swiss', or 'knockout'")

        tournament_id = _required_string(raw, "id")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", tournament_id):
            raise ValueError("id may contain only letters, numbers, dots, underscores, and hyphens")
        name = _required_string(raw, "name")
        engine_items = raw.get("engines")
        if not isinstance(engine_items, list) or len(engine_items) < 2:
            raise ValueError("engines must be a list containing at least two engines")

        engines: list[EngineConfig] = []
        for index, item in enumerate(engine_items, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"engines[{index - 1}] must be an object")
            engine_id = _required_string(item, "id")
            engine_name = _required_string(item, "name")
            executable = _required_string(item, "executable")
            args = item.get("args", [])
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise ValueError(f"engines[{index - 1}].args must be a list of strings")
            cwd = item.get("working_directory")
            if cwd is not None and not isinstance(cwd, str):
                raise ValueError(f"engines[{index - 1}].working_directory must be a string")
            if cwd:
                cwd_path = Path(cwd).expanduser()
                if not cwd_path.is_absolute():
                    cwd_path = config_path.parent / cwd_path
                cwd = str(cwd_path.resolve())
            protocol = item.get("protocol", "xboard")
            if not isinstance(protocol, str):
                raise ValueError(f"engines[{index - 1}].protocol must be a string")
            protocol = protocol.lower()
            if protocol not in {"xboard", "uci"}:
                raise ValueError(f"unsupported protocol for {engine_name}: {protocol}")
            engines.append(
                EngineConfig(
                    id=engine_id,
                    name=engine_name,
                    executable=executable,
                    args=tuple(args),
                    working_directory=cwd,
                    protocol=protocol,
                )
            )

        ids = [engine.id for engine in engines]
        if len(ids) != len(set(ids)):
            raise ValueError("engine IDs must be unique")

        tc = raw.get("time_control", {})
        if not isinstance(tc, dict):
            raise ValueError("time_control must be an object")
        minutes = _positive_int(tc, "minutes", 5, allow_zero=False)
        increment = _positive_int(tc, "increment_seconds", 0, allow_zero=True)
        moves = _positive_int(tc, "moves_per_session", 0, allow_zero=True)
        games_per_pairing = _positive_int(raw, "games_per_pairing", 2, allow_zero=False)
        armageddon_raw = raw.get("armageddon", {})
        if not isinstance(armageddon_raw, dict):
            raise ValueError("armageddon must be an object")
        armageddon_enabled = armageddon_raw.get(
            "enabled", tournament_format == "knockout"
        )
        if not isinstance(armageddon_enabled, bool):
            raise ValueError("armageddon.enabled must be a boolean")
        armageddon_after_sudden_death_games = _positive_int(
            armageddon_raw, "after_sudden_death_games", 4, allow_zero=True
        )
        black_time_odds = armageddon_raw.get("black_time_odds", 2.0)
        if isinstance(black_time_odds, bool) or not isinstance(
            black_time_odds, (int, float)
        ):
            raise ValueError(
                "armageddon.black_time_odds must be a finite number greater than 1"
            )
        try:
            black_time_odds = float(black_time_odds)
        except (OverflowError, ValueError):
            raise ValueError(
                "armageddon.black_time_odds must be a finite number greater than 1"
            ) from None
        if not math.isfinite(black_time_odds) or black_time_odds <= 1.0:
            raise ValueError(
                "armageddon.black_time_odds must be a finite number greater than 1"
            )
        rounds = (
            _positive_int(raw, "rounds", 0, allow_zero=False)
            if tournament_format == "swiss" else None
        )
        bye_value = validate_bye_value(raw.get("bye_value", 1.0))
        if tournament_format == "knockout":
            count = len(engines)
            if count < 2 or count & (count - 1):
                raise ValueError("a knockout tournament requires a power-of-two number of engines (at least 2)")
        xboard = raw.get("xboard", "xboard")
        if not isinstance(xboard, str) or not xboard:
            raise ValueError("xboard must be a nonempty executable path")
        xboard_args = raw.get("xboard_args", [])
        if not isinstance(xboard_args, list) or not all(isinstance(a, str) for a in xboard_args):
            raise ValueError("xboard_args must be a list of strings")

        return cls(
            id=tournament_id,
            name=name,
            engines=tuple(engines),
            xboard=xboard,
            xboard_args=tuple(xboard_args),
            minutes=minutes,
            increment=increment,
            moves_per_session=moves,
            games_per_pairing=games_per_pairing,
            format=tournament_format,
            rounds=rounds,
            bye_value=float(bye_value),
            armageddon_enabled=armageddon_enabled,
            armageddon_after_sudden_death_games=armageddon_after_sudden_death_games,
            armageddon_black_time_odds=black_time_odds,
        )


def _required_string(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    return value.strip()


def _positive_int(
    data: dict[str, Any], key: str, default: int, *, allow_zero: bool
) -> int:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    if value < 0 or (value == 0 and not allow_zero):
        qualifier = "nonnegative" if allow_zero else "positive"
        raise ValueError(f"{key} must be {qualifier}")
    return value
