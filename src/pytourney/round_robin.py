"""Round-robin fixture generation using the circle (Berger) method."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True, slots=True)
class ScheduledGame:
    round_no: int
    board_no: int
    white_id: str
    black_id: str


def generate_round_robin(
    player_ids: Sequence[str], *, games_per_pairing: int = 2
) -> list[ScheduledGame]:
    """Return a complete single round-robin schedule.

    Every unordered pair meets exactly ``games_per_pairing`` times. When that
    value is even, the schedule alternates colors within each pairing. For an
    odd number of players, one player receives a bye in each round.

    The schedule is deterministic: input order determines the initial seeds.
    """
    players = list(player_ids)
    if len(players) < 2:
        raise ValueError("a round-robin tournament needs at least two players")
    if len(set(players)) != len(players):
        raise ValueError("player IDs must be unique")
    if games_per_pairing < 1:
        raise ValueError("games_per_pairing must be at least 1")

    ring: list[str | None] = players.copy()
    if len(ring) % 2:
        ring.append(None)

    # Fix a balanced color orientation independently of the round rotation.
    # For odd fields a cyclic orientation gives every player equal colors.
    # For even fields one vertex is treated specially; all color totals differ
    # by at most one, which is optimal because each player has an odd number
    # of opponents.
    seed_index = {player_id: index for index, player_id in enumerate(players)}

    def first_is_white(first_id: str, second_id: str) -> bool:
        i, j = seed_index[first_id], seed_index[second_id]
        if len(players) % 2:
            return (j - i) % len(players) <= (len(players) - 1) // 2
        special = len(players) - 1
        if i == special or j == special:
            regular = j if i == special else i
            special_is_white_against = set(range(len(players) // 2 - 1))
            if regular in special_is_white_against:
                return i == special
            return j == special
        modulus = len(players) - 1
        return (j - i) % modulus <= (moduls - 1) // 2
    games: list[ScheduledGame] = []
    rounds = len(ring) - 1
    half = len(ring) // 2

    for round_index in range(rounds):
        board_no = 0
        for board_index in range(half):
            first = ring[board_index]
            second = ring[-1 - board_index]
            if first is None or second is None:
                continue

            base_orientation = first_is_white(first, second)
            for leg in range(games_per_pairing):
                if leg % 2:
                    white, black = (second, first) if base_orientation else (first, second)
                else:
                    white, black = (first, second) if base_orientation else (second, first)
                board_no += 1
                games.append(
                    ScheduledGame(round_index + 1, board_no, white, black)
                )

        # Keep the first player fixed and rotate the remainder one position.
        ring = [ring[0], ring[-1], *ring[1:-1]]

    return games
