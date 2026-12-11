from collections import Counter, defaultdict

import pytest

from pytourney.round_robin import generate_round_robin


@pytest.mark.parametrize("count", range(2, 13))
@pytest.mark.parametrize("games_per_pairing", [1, 2, 4])
def test_complete_round_robin(count, games_per_pairing):
    players = [f"p{i}" for i in range(count)]
    games = generate_round_robin(players, games_per_pairing=games_per_pairing)
    pairs = Counter(frozenset((game.white_id, game.black_id)) for game in games)
    expected = {
        frozenset((players[i], players[j]))
        for i in range(count) for j in range(i + 1, count)
    }
    assert set(pairs) == expected
    assert set(pairs.values()) == {games_per_pairing}
    assert len(games) == count * (count - 1) // 2 * games_per_pairing

    appearances = defaultdict(list)
    for game in games:
        appearances[game.round_no].extend((game.white_id, game.black_id))
    expected_rounds = count if count % 2 else count - 1
    assert len(appearances) == expected_rounds * games_per_pairing
    for round_players in appearances.values():
        assert len(round_players) == len(set(round_players))


def test_double_round_robin_reverses_colors_within_each_pair():
    games = generate_round_robin(["a", "b", "c", "d", "e"], games_per_pairing=2)
    by_pair = defaultdict(list)
    for game in games:
        by_pair[frozenset((game.white_id, game.black_id))].append(game)
    for pair_games in by_pair.values():
        assert len(pair_games) == 2
        assert pair_games[0].white_id == pair_games[1].black_id
        assert pair_games[0].black_id == pair_games[1].white_id


@pytest.mark.parametrize("count", range(2, 13))
def test_single_game_color_balance_is_optimal(count):
    games = generate_round_robin([f"p{i}" for i in range(count)], games_per_pairing=1)
    difference = Counter()
    for game in games:
        difference[game.white_id] += 1
        difference[game.black_id] -= 1
    assert max(abs(value) for value in difference.values()) <= 1


@pytest.mark.parametrize(
    "players,games_per_pairing",
    [(["a"], 1), (["a", "a"], 1), (["a", "b"], 0)],
)
def test_invalid_schedule_inputs_are_rejected(players, games_per_pairing):
    with pytest.raises(ValueError):
        generate_round_robin(players, games_per_pairing=games_per_pairing)
