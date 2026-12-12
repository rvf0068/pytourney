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
    match_no: int | None = None
    game_no: int | None = None


def generate_round_robin(
    player_ids: Sequence[str], *, games_per_pairing: int = 2
) -> list[ScheduledGame]:
    """Return a complete round-robin schedule with balanced colors.

    Each leg is a complete RR cycle; odd-numbered legs reverse all colors.
    For an odd number of players, one player receives a bye in every round.
    The schedule is deterministic: input order determines the initial seeds.
    """
    players = list(player_ids)
    if len(players) < 2:
        raise ValueError("a round-robin tournament needs at least two players")
    if len(set(players)) != len(players):
        raise ValueError("player IDs must be unique")
    if isinstance(games_per_pairing, bool) or games_per_pairing < 1:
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
        return (j - i) % modulus <= (modulus - 1) // 2

    games: list[ScheduledGame] = []
    rounds_per_leg = len(ring) - 1
    half = len(ring) // 2

    # A player must never be assigned two games in the same round. Each extra
    # leg gets a complete cycle and alternate legs reverse colors.
    for leg in range(games_per_pairing):
        leg_ring = ring.copy()
        for round_index in range(rounds_per_leg):
            board_no = 0
            for board_index in range(half):
                first = leg_ring[board_index]
                second = leg_ring[-1 - board_index]
                if first is None or second is None:
                    continue

                first_white = first_is_white(first, second)
                if leg % 2:
                    first_white = not first_white
                white, black = (first, second) if first_white else (second, first)
                board_no += 1
                games.append(
                    ScheduledGame(
                        leg * rounds_per_leg + round_index + 1,
                        board_no,
                        white,
                        black,
                    )
                )
            leg_ring = [leg_ring[0], leg_ring[-1], *leg_ring[1:-1]]

    return games
