from __future__ import annotations

import pytest

from pytourney.swiss import build_dutch_pairing_state, generate_swiss_pairings


def _players(count: int) -> list[dict]:
    return [
        {"player_id": f"p{i}", "name": f"Player {i}", "seed": i}
        for i in range(1, count + 1)
    ]


def _completed(round_no: int, white: str, black: str, result: str, board_no: int) -> dict:
    return {
        "round_no": round_no,
        "board_no": board_no,
        "white_id": white,
        "black_id": black,
        "result": result,
        "status": "completed",
    }


def test_reconstructs_score_color_float_and_opponent_history():
    players = _players(5)
    games = [
        _completed(1, "p1", "p3", "1-0", 1),
        _completed(1, "p4", "p2", "1/2-1/2", 2),
        _completed(2, "p1", "p2", "1-0", 1),
        _completed(2, "p3", "p4", "0-1", 2),
    ]
    byes = [{"round_no": 1, "player_id": "p5", "bye_type": "U"}]

    state = build_dutch_pairing_state(
        players, games, byes, round_number=3
    )
    by_seed = {player["id"]: player for player in state.players}

    assert {seed: player["score"] for seed, player in by_seed.items()} == {
        1: 2.0, 2: 0.5, 3: 0.0, 4: 1.5, 5: 1.0
    }
    assert by_seed[1]["color_hist"] == ["white", "white"]
    assert by_seed[2]["color_hist"] == ["black", "black"]
    assert by_seed[3]["color_hist"] == ["black", "white"]
    assert by_seed[4]["color_hist"] == ["white", "black"]
    assert by_seed[5]["color_hist"] == ["none", "none"]

    assert by_seed[1]["float_history"] == ["none", "down"]
    assert by_seed[2]["float_history"] == ["none", "up"]
    assert by_seed[3]["float_history"] == ["none", "up"]
    assert by_seed[4]["float_history"] == ["none", "down"]
    assert by_seed[5]["float_history"] == ["none", "none"]

    assert by_seed[5]["bye_count"] == 1
    assert by_seed[5]["forfeit_win_count"] == 0
    assert state.previous_pairings == {(1, 3), (2, 4), (1, 2), (3, 4)}


def test_full_point_forfeit_bye_is_tracked_separately_from_pab():
    state = build_dutch_pairing_state(
        _players(3),
        [],
        [{"round_no": 1, "player_id": "p3", "bye_type": "F"}],
        round_number=2,
    )
    p3 = next(player for player in state.players if player["id"] == 3)
    assert p3["score"] == 1.0
    assert p3["bye_count"] == 0
    assert p3["forfeit_win_count"] == 1


def test_half_point_and_zero_point_byes_have_their_correct_scores():
    state = build_dutch_pairing_state(
        _players(4),
        [],
        [
            {"round_no": 1, "player_id": "p3", "bye_type": "H"},
            {"round_no": 1, "player_id": "p4", "bye_type": "Z"},
        ],
        round_number=2,
    )
    by_seed = {player["id"]: player for player in state.players}
    assert by_seed[3]["score"] == 0.5
    assert by_seed[4]["score"] == 0.0
    assert by_seed[3]["bye_count"] == by_seed[4]["bye_count"] == 0


def test_round_one_matches_the_dutch_six_player_half_split_fixture():
    pairings = generate_swiss_pairings(
        _players(6), [], round_number=1, total_rounds=5
    )
    pairs = {
        frozenset((pairing.white_id, pairing.black_id))
        for pairing in pairings
    }
    assert pairs == {
        frozenset(("p1", "p4")),
        frozenset(("p2", "p5")),
        frozenset(("p3", "p6")),
    }
    # The Dutch engine's internal rows start with table=0, but its final
    # output pass assigns sequential, positive table numbers.
    assert [pairing.board_no for pairing in pairings] == [1, 2, 3]


def test_odd_field_receives_one_pairing_allocated_bye():
    pairings = generate_swiss_pairings(
        _players(5), [], round_number=1, total_rounds=5
    )
    byes = [pairing for pairing in pairings if pairing.is_bye]
    games = [pairing for pairing in pairings if not pairing.is_bye]

    assert len(byes) == 1
    assert byes[0].white_id == "p5"
    assert byes[0].bye_type == "U"
    assert len(games) == 2


def test_second_round_avoids_all_previous_opponents():
    players = _players(6)
    first_round = generate_swiss_pairings(
        players, [], round_number=1, total_rounds=5
    )
    first_results = [
        _completed(1, pairing.white_id, pairing.black_id, "1-0", pairing.board_no)
        for pairing in first_round
        if pairing.black_id is not None
    ]

    second_round = generate_swiss_pairings(
        players, first_results, round_number=2, total_rounds=5
    )
    previous = {
        frozenset((game["white_id"], game["black_id"]))
        for game in first_results
    }
    actual = {
        frozenset((pairing.white_id, pairing.black_id))
        for pairing in second_round
        if pairing.black_id is not None
    }
    assert not (previous & actual)

    seen = []
    for pairing in second_round:
        seen.append(pairing.white_id)
        if pairing.black_id is not None:
            seen.append(pairing.black_id)
    assert sorted(seen) == sorted(player["player_id"] for player in players)


def test_rejects_duplicate_player_appearance_in_a_prior_round():
    with pytest.raises(ValueError, match="appears more than once"):
        build_dutch_pairing_state(
            _players(3),
            [
                _completed(1, "p1", "p2", "1-0", 1),
                _completed(1, "p1", "p3", "0-1", 2),
            ],
            round_number=2,
        )


def test_incomplete_games_are_ignored_when_reconstructing_history():
    players = _players(4)
    games = [
        _completed(1, "p1", "p3", "1-0", 1),
        {
            "round_no": 2,
            "board_no": 1,
            "white_id": "p1",
            "black_id": "p2",
            "result": None,
            "status": "scheduled",
        },
    ]
    state = build_dutch_pairing_state(players, games, round_number=2)
    by_seed = {player["id"]: player for player in state.players}
    assert by_seed[1]["score"] == 1.0
    assert len(by_seed[1]["color_hist"]) == 1
