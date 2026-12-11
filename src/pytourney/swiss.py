"""Adapter between PyTourney records and caissify-pairings' Dutch engine.

This module deliberately stops at the pairing boundary. Tournament-round
persistence and orchestration are added separately; the functions here are
pure with respect to the database and can be tested independently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from caissify_pairings import generate_pairings

from .models import validate_result


@dataclass(frozen=True, slots=True)
class DutchPairingState:
    """Snapshot passed to caissify-pairings for one Swiss round."""

    players: list[dict]
    previous_pairings: set[tuple[int, int]]
    player_ids: dict[int, str]


@dataclass(frozen=True, slots=True)
class SwissPairing:
    """One game or pairing-allocated bye returned by the Dutch engine."""

    board_no: int
    white_id: str
    black_id: str | None
    bye_type: str | None = None
    float_type: str | None = None
    violations: tuple[str, ...] = ()

    @property
    def is_bye(self) -> bool:
        return self.black_id is None


_BYE_POINTS = {"U": 1.0, "F": 1.0, "H": 0.5, "Z": 0.0}


def _required_int(row: Mapping[str, object], field: str, context: str) -> int:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{context}: {field} must be an integer")
    return value


def _required_text(row: Mapping[str, object], field: str, context: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{context}: {field} must be a nonempty string")
    return value


def build_dutch_pairing_state(
    players: Iterable[Mapping[str, object]],
    games: Iterable[Mapping[str, object]],
    byes: Iterable[Mapping[str, object]] = (),
    *,
    round_number: int,
    bye_value: float = 1.0,
) -> DutchPairingState:
    """Reconstruct the Dutch engine's required state from prior tournament data.

    players are PyTourney player rows (player_id, name, seed). games may
    contain the full games table; only completed games from rounds before
    round_number contribute. byes contains prior bye records with round_no,
    player_id, and bye_type.

    The engine requires one colour and float-history entry per previous round.
    An unplayed round, including a bye, is represented by "none". Float
    directions are derived from the two opponents' scores immediately before
    the round, as specified by caissify-pairings.
    """
    if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
        raise ValueError("round_number must be a positive integer")
    if isinstance(bye_value, bool) or not isinstance(bye_value, (int, float)) or bye_value < 0:
        raise ValueError("bye_value must be a nonnegative number")

    player_rows = list(players)
    if len(player_rows) < 2:
        raise ValueError("a Swiss tournament requires at least two players")

    player_ids: dict[int, str] = {}
    seed_by_player: dict[str, int] = {}
    name_by_player: dict[str, str] = {}
    for index, row in enumerate(player_rows, start=1):
        context = f"players[{index - 1}]"
        player_id = _required_text(row, "player_id", context)
        name = _required_text(row, "name", context)
        seed = _required_int(row, "seed", context)
        if seed < 1:
            raise ValueError(f"{context}: seed must be positive")
        if player_id in seed_by_player:
            raise ValueError(f"duplicate player ID: {player_id!r}")
        if seed in player_ids:
            raise ValueError(f"duplicate player seed: {seed}")
        player_ids[seed] = player_id
        seed_by_player[player_id] = seed
        name_by_player[player_id] = name

    scores = {player_id: 0.0 for player_id in seed_by_player}
    color_history = {player_id: [] for player_id in seed_by_player}
    float_history = {player_id: [] for player_id in seed_by_player}
    bye_count = {player_id: 0 for player_id in seed_by_player}
    forfeit_win_count = {player_id: 0 for player_id in seed_by_player}
    previous_pairings: set[tuple[int, int]] = set()

    games_by_round: dict[int, list[Mapping[str, object]]] = {}
    for index, game in enumerate(games):
        context = f"games[{index}]"
        status = game.get("status", "completed")
        if status != "completed":
            continue
        round_no = _required_int(game, "round_no", context)
        if round_no < 1 or round_no >= round_number:
            raise ValueError(
                f"{context}: completed game round {round_no} is not before "
                f"requested round {round_number}"
            )
        games_by_round.setdefault(round_no, []).append(game)

    byes_by_round: dict[int, list[Mapping[str, object]]] = {}
    for index, bye in enumerate(byes):
        context = f"byes[{index}]"
        round_no = _required_int(bye, "round_no", context)
        if round_no < 1 or round_no >= round_number:
            raise ValueError(
                f"{context}: bye round {round_no} is not before "
                f"requested round {round_number}"
            )
        player_id = _required_text(bye, "player_id", context)
        if player_id not in seed_by_player:
            raise ValueError(f"{context}: unknown player {player_id!r}")
        bye_type = _required_text(bye, "bye_type", context)
        if bye_type not in _BYE_POINTS:
            raise ValueError(f"{context}: unsupported bye type {bye_type!r}")
        byes_by_round.setdefault(round_no, []).append(bye)

    for round_no in range(1, round_number):
        round_colors = {player_id: "none" for player_id in seed_by_player}
        round_floats = {player_id: "none" for player_id in seed_by_player}
        seen: set[str] = set()

        # Float directions depend on scores before this round, so compute
        # them before applying any result from this round.
        for game in sorted(
            games_by_round.get(round_no, []),
            key=lambda item: int(item.get("board_no", 0)),
        ):
            context = f"round {round_no} game"
            white_id = _required_text(game, "white_id", context)
            black_id = _required_text(game, "black_id", context)
            if white_id not in seed_by_player or black_id not in seed_by_player:
                raise ValueError(f"{context}: game contains an unknown player")
            if white_id == black_id:
                raise ValueError(f"{context}: a player cannot play itself")
            if white_id in seen or black_id in seen:
                raise ValueError(f"round {round_no}: a player appears more than once")
            seen.update((white_id, black_id))

            result = game.get("result")
            if not isinstance(result, str):
                raise ValueError(f"{context}: completed game has no result")
            validate_result(result)

            white_score, black_score = scores[white_id], scores[black_id]
            if white_score > black_score:
                round_floats[white_id], round_floats[black_id] = "down", "up"
            elif white_score < black_score:
                round_floats[white_id], round_floats[black_id] = "up", "down"

            round_colors[white_id] = "white"
            round_colors[black_id] = "black"
            previous_pairings.add(tuple(sorted((
                seed_by_player[white_id], seed_by_player[black_id]
            ))))

            if result == "1-0":
                scores[white_id] += 1.0
            elif result == "0-1":
                scores[black_id] += 1.0
            else:
                scores[white_id] += 0.5
                scores[black_id] += 0.5

        for bye in byes_by_round.get(round_no, []):
            player_id = str(bye["player_id"])
            if player_id in seen:
                raise ValueError(
                    f"round {round_no}: player {player_id!r} has both a game and a bye"
                )
            seen.add(player_id)
            bye_type = str(bye["bye_type"])
            scores[player_id] += (
                float(bye_value) if bye_type == "U" else _BYE_POINTS[bye_type]
            )
            # Dutch treats a pairing-allocated bye (U) and a full-point
            # forfeit (F) as bye-ineligible; a half-point bye is not.
            if bye_type == "U":
                bye_count[player_id] += 1
            elif bye_type == "F":
                forfeit_win_count[player_id] += 1

        for player_id in seed_by_player:
            color_history[player_id].append(round_colors[player_id])
            float_history[player_id].append(round_floats[player_id])

    engine_players = [
        {
            "id": seed_by_player[player_id],
            "name": name_by_player[player_id],
            "score": scores[player_id],
            "rating": 0,
            "starting_number": seed_by_player[player_id],
            "color_hist": color_history[player_id],
            "float_history": float_history[player_id],
            "bye_count": bye_count[player_id],
            "forfeit_win_count": forfeit_win_count[player_id],
        }
        for player_id in seed_by_player
    ]
    return DutchPairingState(
        players=engine_players,
        previous_pairings=previous_pairings,
        player_ids=player_ids,
    )


def generate_swiss_pairings(
    players: Iterable[Mapping[str, object]],
    games: Iterable[Mapping[str, object]],
    byes: Iterable[Mapping[str, object]] = (),
    *,
    round_number: int,
    total_rounds: int,
    bye_value: float = 1.0,
    max_byes_per_player: int = 1,
) -> list[SwissPairing]:
    """Generate one FIDE Dutch Swiss round from PyTourney's stored history.

    The returned rows preserve engine flags such as bye type, float type, and
    absolute-criteria violations. The caller decides how to persist and present
    those records.
    """
    if isinstance(total_rounds, bool) or not isinstance(total_rounds, int) or total_rounds < 1:
        raise ValueError("total_rounds must be a positive integer")
    if round_number > total_rounds:
        raise ValueError("round_number cannot exceed total_rounds")
    if isinstance(max_byes_per_player, bool) or not isinstance(max_byes_per_player, int):
        raise ValueError("max_byes_per_player must be an integer")
    if max_byes_per_player < 1:
        raise ValueError("max_byes_per_player must be positive")

    state = build_dutch_pairing_state(
        players,
        games,
        byes,
        round_number=round_number,
        bye_value=bye_value,
    )
    rows = generate_pairings(
        system="dutch",
        players=state.players,
        previous_pairings=state.previous_pairings,
        round_number=round_number,
        total_rounds=total_rounds,
        bye_value=bye_value,
        max_byes_per_player=max_byes_per_player,
    )

    seen: set[str] = set()
    converted: list[SwissPairing] = []
    tables: set[int] = set()
    for index, row in enumerate(rows):
        context = f"Dutch engine output[{index}]"
        white_seed = row.get("white_id")
        if isinstance(white_seed, bool) or not isinstance(white_seed, int):
            raise ValueError(f"{context}: white_id must be an integer")
        if white_seed not in state.player_ids:
            raise ValueError(f"{context}: unknown white player ID {white_seed}")
        white_id = state.player_ids[white_seed]

        black_seed = row.get("black_id")
        is_bye = row.get("bye") is True
        if is_bye:
            if black_seed is not None:
                raise ValueError(f"{context}: bye must have black_id=None")
            black_id = None
            bye_type = row.get("bye_type", "U")
            if bye_type not in _BYE_POINTS:
                raise ValueError(f"{context}: unsupported bye type {bye_type!r}")
        else:
            if isinstance(black_seed, bool) or not isinstance(black_seed, int):
                raise ValueError(f"{context}: black_id must be an integer for a game")
            if black_seed not in state.player_ids:
                raise ValueError(f"{context}: unknown black player ID {black_seed}")
            black_id = state.player_ids[black_seed]
            if black_id == white_id:
                raise ValueError(f"{context}: a player cannot play itself")
            bye_type = None

        table = row.get("table")
        if isinstance(table, bool) or not isinstance(table, int) or table < 1:
            raise ValueError(f"{context}: table must be a positive integer")
        if table in tables:
            raise ValueError(f"Dutch engine returned duplicate table number {table}")
        tables.add(table)

        participants = [white_id] + ([black_id] if black_id is not None else [])
        if any(player_id in seen for player_id in participants):
            raise ValueError(f"{context}: a player appears in more than one pairing")
        seen.update(participants)

        float_type = row.get("float_type")
        if float_type is not None and float_type not in {"up", "down", "none"}:
            raise ValueError(f"{context}: invalid float_type {float_type!r}")
        violations = row.get("violations", ())
        if not isinstance(violations, (list, tuple)) or not all(
            isinstance(value, str) for value in violations
        ):
            raise ValueError(f"{context}: violations must be a list of strings")

        converted.append(
            SwissPairing(
                board_no=table,
                white_id=white_id,
                black_id=black_id,
                bye_type=str(bye_type) if bye_type is not None else None,
                float_type=str(float_type) if float_type is not None else None,
                violations=tuple(violations),
            )
        )

    expected = set(state.player_ids.values())
    if seen != expected:
        missing = sorted(expected - seen)
        extra = sorted(seen - expected)
        raise ValueError(
            "Dutch engine did not return exactly one pairing per player; "
            f"missing={missing}, extra={extra}"
        )
    return converted
