"""Seeded single-elimination bracket generation and match scoring."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Sequence
from .round_robin import ScheduledGame

@dataclass(frozen=True, slots=True)
class KnockoutPairing:
    match_no: int
    player1_id: str
    player2_id: str

def seeded_order(size: int) -> list[int]:
    if size < 2 or size & (size - 1):
        raise ValueError("knockout size must be a power of two of at least 2")
    order = [1, 2]
    current = 2
    while current < size:
        current *= 2
        order = [seed for old in order for seed in (old, current + 1 - old)]
    return order

def generate_knockout_pairings(player_ids: Sequence[str]) -> list[KnockoutPairing]:
    players = list(player_ids)
    if len(players) < 2 or len(players) & (len(players) - 1):
        raise ValueError("knockout tournaments require a power-of-two field of at least 2")
    if len(set(players)) != len(players):
        raise ValueError("player IDs must be unique")
    order = seeded_order(len(players))
    return [KnockoutPairing(i + 1, players[order[2*i]-1], players[order[2*i+1]-1])
            for i in range(len(players)//2)]

def game_schedule(round_no: int, pairings: Sequence[KnockoutPairing],
                  games_per_match: int, first_board: int = 1) -> list[ScheduledGame]:
    if isinstance(games_per_match, bool) or games_per_match < 1:
        raise ValueError("games_per_pairing must be at least 1")
    games = []
    board = first_board
    for pairing in pairings:
        for game_no in range(1, games_per_match + 1):
            white, black = pairing.player1_id, pairing.player2_id
            if game_no % 2 == 0:
                white, black = black, white
            games.append(ScheduledGame(round_no, board, white, black,
                                       pairing.match_no, game_no))
            board += 1
    return games

def match_winner(
    games: Sequence[dict], player1_id: str, player2_id: str,
    *, armageddon_after_games: int | None = None,
) -> str | None:
    score1 = score2 = 0
    for game in games:
        if game["status"] != "completed":
            continue
        result = game["result"]
        if result == "1-0":
            score1 += game["white_id"] == player1_id
            score2 += game["white_id"] == player2_id
        elif result == "0-1":
            score1 += game["black_id"] == player1_id
            score2 += game["black_id"] == player2_id
    if score1 > score2:
        return player1_id
    if score2 > score1:
        return player2_id

    # In Armageddon, Black wins the match if the decider is drawn.
    if armageddon_after_games is not None:
        decider_no = armageddon_after_games + 1
        decider = next(
            (
                game for game in games
                if game.get("game_no") == decider_no
                and game["status"] == "completed"
            ),
            None,
        )
        if decider is not None and decider["result"] == "1/2-1/2":
            return decider["black_id"]
    return None
