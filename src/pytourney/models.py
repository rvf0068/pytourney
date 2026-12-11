"""Small domain models used by the tournament store."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class TournamentFormat(StrEnum):
    ROUND_ROBIN = "round_robin"
    SWISS = "swiss"


class TournamentStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    PAUSED = "paused"
    FINISHED = "finished"


class GameStatus(StrEnum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Player:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class GameResult:
    white_id: str
    black_id: str
    result: str
    termination: str | None = None
    pgn_path: str | None = None


VALID_RESULTS = {"1-0", "0-1", "1/2-1/2", "*"}


def validate_result(result: str) -> None:
    if result not in VALID_RESULTS:
        raise ValueError(
            f"invalid chess result {result!r}; expected one of "
            f"{', '.join(sorted(VALID_RESULTS))}"
        )
