"""Human-readable tournament reports."""

from __future__ import annotations

from collections import Counter

from .storage import TournamentStore


def _format_match_points(points: float) -> str:
    """Format a match score using ½ for a half-point."""
    whole = int(points)
    fraction = points - whole
    if abs(fraction) < 1e-9:
        return str(whole)
    if abs(fraction - 0.5) < 1e-9:
        return f"{whole}½" if whole else "½"
    return format(points, ".15g")


def _format_swiss_crosstable(store: TournamentStore, tournament_id: str) -> str:
    tournament = store.tournament(tournament_id)
    standings = store.standings(tournament_id)
    players = {row["player_id"]: row for row in store.players(tournament_id)}
    rank_by_id = {
        row["player_id"]: rank for rank, row in enumerate(standings, start=1)
    }
    rounds = int(tournament["rounds"] or 0)

    # Each cell records the opponent's current rank, the player's color,
    # and the result from that player's point of view.
    cells = {
        (player_id, round_no): "-"
        for player_id in players
        for round_no in range(1, rounds + 1)
    }
    result_points = {
        "1-0": (1.0, 0.0),
        "0-1": (0.0, 1.0),
        "1/2-1/2": (0.5, 0.5),
    }
    for game in store.games(tournament_id):
        white_id, black_id = game["white_id"], game["black_id"]
        if game["status"] == "completed" and game["result"] in result_points:
            white_points, black_points = result_points[game["result"]]
            white_result = _format_match_points(white_points)
            black_result = _format_match_points(black_points)
        else:
            white_result = black_result = "."
        cells[(white_id, game["round_no"])] = (
            f"{rank_by_id[black_id]}w{white_result}"
        )
        cells[(black_id, game["round_no"])] = (
            f"{rank_by_id[white_id]}b{black_result}"
        )

    for bye in store.byes(tournament_id):
        cells[(bye["player_id"], bye["round_no"])] = (
            f"bye{_format_match_points(float(bye['points']))}"
        )

    rank_width = max(3, len(str(len(standings))))
    name_width = max(4, *(len(row["name"]) for row in standings))
    round_labels = [f"{round_no}.Rd" for round_no in range(1, rounds + 1)]
    round_widths = [
        max(
            len(label),
            *(len(cells[(player_id, round_no)]) for player_id in players),
        )
        for round_no, label in enumerate(round_labels, start=1)
    ]
    points_width = max(3, *(len(f"{float(row['points']):.1f}") for row in standings))
    sb_width = max(2, *(len(f"{float(row['sonneborn_berger']):.2f}") for row in standings))

    header = f"{'Rk.':>{rank_width}}  {'Name':<{name_width}}"
    for label, width in zip(round_labels, round_widths):
        header += f" {label:>{width}}"
    header += f" {'Pts':>{points_width}} {'SB':>{sb_width}}"
    lines = [header, "-" * len(header)]

    for rank, standing in enumerate(standings, start=1):
        player_id = standing["player_id"]
        line = f"{rank:>{rank_width}}  {standing['name']:<{name_width}}"
        for round_no, width in enumerate(round_widths, start=1):
            line += f" {cells[(player_id, round_no)]:>{width}}"
        line += (
            f" {float(standing['points']):>{points_width}.1f}"
            f" {float(standing['sonneborn_berger']):>{sb_width}.2f}"
        )
        lines.append(line)

    lines.extend([
        "",
        "Round entries show opponent rank, color (w/b), and result; ½ denotes a draw.",
        "BYE entries show the points awarded.",
    ])
    return "\n".join(lines)


def _format_knockout_crosstable(store: TournamentStore, tournament_id: str) -> str:
    players = {p["player_id"]: p["name"] for p in store.players(tournament_id)}
    lines = ["Round  Match  Player 1                         Player 2                         Score  Winner",
             "-" * 100]
    for match in store.knockout_matches(tournament_id):
        games = store.knockout_match_games(tournament_id, match["round_no"], match["match_no"])
        score = {match["player1_id"]: 0, match["player2_id"]: 0}
        for game in games:
            if game["status"] != "completed":
                continue
            if game["result"] == "1-0":
                score[game["white_id"]] += 1
            elif game["result"] == "0-1":
                score[game["black_id"]] += 1
            elif game["result"] == "1/2-1/2":
                score[match["player1_id"]] += 0.5
                score[match["player2_id"]] += 0.5
        winner = players.get(match["winner_id"], "—")
        lines.append(
            f"{match['round_no']:>5}  {match['match_no']:>5}  "
            f"{players[match['player1_id']]:<32} {players[match['player2_id']]:<32} "
            f"{score[match['player1_id']]:g}–{score[match['player2_id']]:g}  {winner}"
        )
    return "\n".join(lines)


def format_crosstable(store: TournamentStore, tournament_id: str) -> str:
    tournament = store.tournament(tournament_id)
    if tournament["format"] == "swiss":
        return _format_swiss_crosstable(store, tournament_id)
    if tournament["format"] == "knockout":
        return _format_knockout_crosstable(store, tournament_id)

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
                value = _format_match_points(scores[(player_id, opponent_id)])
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
    return "\n".join(lines)


def format_pairings(store: TournamentStore, tournament_id: str) -> str:
    store.tournament(tournament_id)
    tournament = store.tournament(tournament_id)
    players = {row["player_id"]: row["name"] for row in store.players(tournament_id)}
    lines = []
    games = store.games(tournament_id)
    if tournament["format"] == "knockout":
        for match in store.knockout_matches(tournament_id):
            lines.append(
                f"Round {match['round_no']}, match {match['match_no']}: "
                f"{players[match['player1_id']]} vs {players[match['player2_id']]} "
                f"[{match['status']}]"
            )
            for game in store.knockout_match_games(tournament_id, match["round_no"], match["match_no"]):
                result = f", {game['result']}" if game["result"] else ""
                lines.append(
                    f"  Game {game['game_no']}: {players[game['white_id']]} - "
                    f"{players[game['black_id']]} [{game['status']}{result}]"
                )
    elif tournament["format"] == "swiss":
        byes = store.byes(tournament_id)
        entries = [(g["round_no"], g["board_no"], "game", g) for g in games]
        entries.extend((b["round_no"], b["board_no"], "bye", b) for b in byes)
        for round_no, board_no, kind, row in sorted(entries, key=lambda item: (item[0], item[1])):
            if kind == "game":
                result = f", {row['result']}" if row["result"] else ""
                lines.append(
                    f"Round {round_no}, board {board_no}: "
                    f"{players[row['white_id']]} - {players[row['black_id']]} "
                    f"[{row['status']}{result}]"
                )
            else:
                lines.append(
                    f"Round {round_no}, board {board_no}: {players[row['player_id']]} "
                    f"- bye ({row['bye_type']}, {format(float(row['points']), '.15g')} pt)"
                )
    else:
        for game_number, game in enumerate(games, start=1):
            result = f", {game['result']}" if game["result"] else ""
            lines.append(
                f"Game {game_number}: {players[game['white_id']]} - "
                f"{players[game['black_id']]} "
                f"[{game['status']}{result}]"
            )
    return "\n".join(lines) if lines else "No games scheduled."
