"""Human-readable tournament reports."""

from __future__ import annotations

from collections import Counter

from .storage import TournamentStore


def format_crosstable(store: TournamentStore, tournament_id: str) -> str:
    store.tournament(tournament_id)
    standings = store.standings(tournament_id)
    players_by_id = {
        row["player_id"]: row for row in store.players(tournament_id)
    }
    # The matrix rows and columns use the same order as the final standings.
    players = [players_by_id[row["player_id"]] for row in standings]
    _, scores = store.crosstable_data(tournament_id)
    short_names = [str(i) for i in range(1, len(players) + 1)]
    name_width = max(8, min(24, max((len(row["name"]) for row in players), default=8)))
    cell_width = max(3, len(str(len(players))) + 1)
    # Sonneborn-Berger is useful to show when points alone leave a tie.
    show_sb = len({float(row["points"]) for row in standings}) < len(standings)
    sb_width = 7

    header = f"{'No.':>3}  {'Engine':<{name_width}} "
    header += " ".join(f"{number:>{cell_width}}" for number in short_names)
    header += f" {'Pts':>5}"
    if show_sb:
        header += f" {'SB':>{sb_width}}"
    lines = [header, "-" * len(header)]
    for index, (player, standing) in enumerate(zip(players, standings), start=1):
        player_id = player["player_id"]
        fields = []
        for opponent in players:
            opponent_id = opponent["player_id"]
            if player_id == opponent_id:
                value = "-"
            elif (player_id, opponent_id) not in scores:
                value = "."
            else:
                points = scores[(player_id, opponent_id)]
                value = str(int(points)) if points.is_integer() else f"{points:.1f}"
            fields.append(f"{value:>{cell_width}}")
        line = (
            f"{index:>3}  {player['name']:<{name_width}} "
            + " ".join(fields)
            + f" {float(standing['points']):>5.1f}"
        )
        if show_sb:
            line += f" {float(standing['sonneborn_berger']):>{sb_width}.2f}"
        lines.append(line)

    lines.extend(["", "Column numbers identify the engines in the leftmost column.", ""])
    lines.append("Standings:")
    tie_counts = Counter(
        (float(row["points"]), float(row["sonneborn_berger"]))
        for row in standings
    )
    previous_key = None
    rank = 0
    unresolved_tie = False
    for position, row in enumerate(standings, start=1):
        key = (float(row["points"]), float(row["sonneborn_berger"]))
        if key != previous_key:
            rank = position
            previous_key = key
        tied = tie_counts[key] > 1
        unresolved_tie = unresolved_tie or tied
        rank_label = f"{rank}=" if tied else str(rank)
        sb_text = f", {float(row['sonneborn_berger']):.2f} SB" if show_sb else ""
        lines.append(
            f"{rank_label:>3}. {row['name']}: {float(row['points']):.1f} pts{sb_text} "
            f"({row['wins']} wins, {row['draws']} draws, {row['losses']} losses)"
        )
    if unresolved_tie:
        lines.extend([
            "",
            "Equal ranks indicate identical points and Sonneborn-Berger scores; "
            "display order within a tie follows initial seed.",
        ])
    return "\\n".join(lines)


def format_pairings(store: TournamentStore, tournament_id: str) -> str:
    store.tournament(tournament_id)
    players = {row["player_id"]: row["name"] for row in store.players(tournament_id)}
    lines = []
    for game_number, game in enumerate(store.games(tournament_id), start=1):
        result = f", {game['result']}" if game["result"] else ""
        lines.append(
            f"Game {game_number}: {players[game['white_id']]} - "
            f"{players[game['black_id']]} "
            f"[{game['status']}{result}]"
        )
    return "\\n".join(lines) if lines else "No games scheduled."
