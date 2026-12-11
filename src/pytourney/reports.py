"""Human-readable tournament reports."""

from __future__ import annotations

from .storage import TournamentStore


def format_crosstable(store: TournamentStore, tournament_id: str) -> str:
    store.tournament(tournament_id)
    players, scores = store.crosstable_data(tournament_id)
    standings = {row["player_id"]: row for row in store.standings(tournament_id)}
    short_names = [str(i) for i in range(1, len(players) + 1)]
    name_width = max(8, min(24, max(len(row["name"]) for row in players)))
    cell_width = max(3, len(str(len(players))) + 1)

    header = f"{'No.':>3}  {'Engine':<{name_width}} "
    header += " ".join(f"{number:>{cell_width}}" for number in short_names)
    header += f" {'Pts':>5}"
    lines = [header, "-" * len(header)]
    for index, player in enumerate(players, start=1):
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
        total = standings[player_id]["points"]
        lines.append(
            f"{index:>3}  {player['name']:<{name_width}} "
            + " ".join(fields)
            + f" {total:>5.1f}"
        )
    lines.extend(["", "Column numbers identify the engines in the leftmost column.", ""])
    lines.append("Standings:")
    for rank, row in enumerate(store.standings(tournament_id), start=1):
        lines.append(
            f"{rank:>3}. {row['name']}: {row['points']:.1f} pts "
            f"({row['wins']} wins, {row['draws']} draws, {row['losses']} losses)"
        )
    return "\n".join(lines)


def format_pairings(store: TournamentStore, tournament_id: str) -> str:
    store.tournament(tournament_id)
    players = {row["player_id"]: row["name"] for row in store.players(tournament_id)}
    lines = []
    for game in store.games(tournament_id):
        lines.append(
            f"R{game['round_no']:>2} B{game['board_no']:>2}: "
            f"{players[game['white_id']]} (White) - {players[game['black_id']]} (Black) "
            f"[{game['status']}{', ' + game['result'] if game['result'] else ''}]"
        )
    return "\n".join(lines) if lines else "No games scheduled."
