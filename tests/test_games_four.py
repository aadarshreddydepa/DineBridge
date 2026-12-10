"""The Four in a Row engine, including full games of generated legal moves."""
from copy import deepcopy

import pytest
from hypothesis import given, strategies as st

from api.games.engines import four


def drop(state, column, now=0):
    return four.apply(state, four._mover(state), {"drop": column}, now)


@pytest.mark.parametrize("moves", [
    (0, 0, 1, 1, 2, 2, 3),
    (0, 1, 0, 1, 0, 1, 0),
    (0, 1, 1, 2, 4, 2, 2, 3, 4, 3, 5, 3, 3),
    (6, 5, 5, 4, 2, 4, 4, 3, 2, 3, 1, 3, 3),
])
def test_wins_in_all_directions(moves):
    state = four.new_game(("one", "two"), "beef", 0)
    winner = four._mover(state)
    for column in moves:
        state = drop(state, column)
    assert state["outcome"] == {"reason": "FINISHED", "winners": [winner]}


def test_turn_order_rotates_in_a_team_and_wrong_players_cannot_drop():
    start = four.new_game(("a", "b", "c", "d"), "beef", 0)
    first_side = start["rotation"]["A"]["players"]
    second_side = start["rotation"]["B"]["players"]
    after_a = drop(start, 0)
    assert four._mover(after_a) == second_side[0]
    assert four._mover(drop(after_a, 0)) == first_side[1]
    before = deepcopy(after_a)
    with pytest.raises(four.IllegalMove, match="NOT_YOUR_TURN"):
        four.apply(after_a, first_side[0], {"drop": 1}, 0)
    assert after_a == before


def test_timed_out_side_forfeits_and_a_player_can_leave():
    state = four.new_game(("a", "b"), "beef", 0)
    winner = state["rotation"]["B"]["players"][0]
    ending = four.advance(state, 100)
    assert ending["outcome"] == {"reason": "FORFEIT", "winners": [winner]}
    assert four.drop(state, four._mover(state), 1)["outcome"] == ending["outcome"]
    assert all(cell is None for row in ending["grid"] for cell in row)
    assert four.advance(ending, 999) is ending


def test_a_full_column_does_not_accept_a_disc():
    state = four.new_game(("a", "b"), "beef", 0)
    for _ in range(four.ROWS):
        state = drop(state, 0)
    with pytest.raises(four.IllegalMove, match="COLUMN_FULL"):
        drop(state, 0)
    with pytest.raises(four.IllegalMove, match="BAD_COLUMN"):
        drop(state, True)
    assert state["turns"] == four.ROWS


@given(st.integers(min_value=0, max_value=2**32), st.lists(st.integers(min_value=0, max_value=41), min_size=42, max_size=42))
def test_generated_games_obey_gravity_and_finish(seed, choices):
    state = four.new_game(("a", "b"), format(seed, "x"), 0)
    for choice in choices:
        if state["over"]:
            break
        available = [column for column, cell in enumerate(state["grid"][0]) if cell is None]
        state = drop(state, available[choice % len(available)])
        a = sum(row.count("A") for row in state["grid"])
        b = sum(row.count("B") for row in state["grid"])
        assert a + b == state["turns"] and 0 <= a - b <= 1
        for column in zip(*state["grid"]):
            assert list(column) == [None] * column.count(None) + [disc for disc in column if disc]
    assert state["over"] and state["turns"] <= four.ROWS * four.COLUMNS
