"""The Pairs rules: examples by hand, then properties over generated games."""
import copy
import json

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from api.games.engines import pairs
from api.games.engines.pairs import FACES, IllegalMove

SEED = "5eed" * 8
PROPERTY = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


def cells_of(state):
    """{face: [cell, cell]} read from the server-side board."""
    found = {}
    for cell, face in enumerate(state["board"]):
        found.setdefault(face, []).append(cell)
    return found


def a_pair(state):
    return next(cells for cells in cells_of(state).values() if not set(cells) & set(state["matched"]))


def two_different(state):
    hidden = [cell for cell in range(len(state["board"])) if cell not in state["matched"]]
    first = hidden[0]
    return first, next(cell for cell in hidden if state["board"][cell] != state["board"][first])


def flip(state, player, cell, now):
    return pairs.apply(state, player, {"flip": cell}, now)


def test_the_board_follows_the_number_of_players_and_the_seed():
    small, large = pairs.new_game(["a", "b", "c"], SEED, 0), pairs.new_game(["a", "b", "c", "d"], SEED, 0)
    assert (len(small["board"]), len(large["board"])) == (16, 20)
    assert all(len(cells) == 2 for cells in cells_of(large).values())
    assert pairs.new_game(["a", "b", "c"], SEED, 0) == small
    assert pairs.new_game(["a", "b", "c"], "abc" * 10, 0)["board"] != small["board"]
    for players in ([], list("abcdefg"), ["a", "a"]):
        with pytest.raises(ValueError):
            pairs.new_game(players, SEED, 0)


def test_a_match_scores_and_keeps_the_turn():
    state = pairs.new_game(["a", "b"], SEED, 100)
    first, second = a_pair(state)
    one = flip(state, "a", first, 101)
    assert (one["open"], one["turn"], one["deadline_at"]) == ([first], "a", 121)
    two = flip(one, "a", second, 103)
    assert (two["matched"], two["open"], two["scores"], two["turn"], two["turns"]) == ([first, second], [], {"a": 1, "b": 0}, "a", 1)
    assert two["deadline_at"] == 123 and two["reveal_until"] is None


def test_a_miss_shows_both_cards_until_the_reveal_ends_then_passes_the_turn():
    state = pairs.new_game(["a", "b"], SEED, 100)
    first, second = two_different(state)
    shown = flip(flip(state, "a", first, 101), "a", second, 102)
    assert (shown["open"], shown["reveal_until"], shown["turn"]) == ([first, second], 103.5, "a")
    view = pairs.view_for(shown, "b")
    assert [view["cards"][cell]["f"] for cell in (first, second)] == [FACES[state["board"][first]], FACES[state["board"][second]]]
    # During the reveal nobody can flip, not even the mover.
    for player in ("a", "b"):
        with pytest.raises(IllegalMove):
            flip(shown, player, 5, 103)
    assert pairs.advance(shown, 103.4) is shown
    after = pairs.advance(shown, 103.5)
    assert (after["open"], after["reveal_until"], after["turn"], after["deadline_at"], after["scores"]) == \
           ([], None, "b", 123.5, {"a": 0, "b": 0})
    assert all(card == {"s": "down"} for card in pairs.view_for(after, "a")["cards"])


@pytest.mark.parametrize("player, move, why", [
    ("b", {"flip": 0}, "NOT_YOUR_TURN"), ("stranger", {"flip": 0}, "NOT_YOUR_TURN"),
    ("a", {"flip": 16}, "BAD_MOVE"), ("a", {"flip": -1}, "BAD_MOVE"), ("a", {"flip": "0"}, "BAD_MOVE"),
    ("a", {"flip": True}, "BAD_MOVE"), ("a", {"flip": 1.0}, "BAD_MOVE"), ("a", {}, "BAD_MOVE"),
    ("a", {"flip": 0, "peek": 1}, "BAD_MOVE"), ("a", [0], "BAD_MOVE"), ("a", None, "BAD_MOVE"),
])
def test_illegal_moves_are_refused_and_change_nothing(player, move, why):
    state = pairs.new_game(["a", "b"], SEED, 0)
    before = copy.deepcopy(state)
    with pytest.raises(IllegalMove) as caught:
        pairs.apply(state, player, move, 1)
    assert caught.value.why == why and state == before


def test_a_card_cannot_be_flipped_twice_or_after_it_is_matched():
    state = pairs.new_game(["a"], SEED, 0)
    first, second = a_pair(state)
    one = flip(state, "a", first, 1)
    with pytest.raises(IllegalMove) as caught:
        flip(one, "a", first, 2)
    assert caught.value.why == "CARD_TAKEN"
    two = flip(one, "a", second, 2)
    with pytest.raises(IllegalMove):
        flip(two, "a", second, 3)


def test_a_timeout_turns_the_open_card_down_and_three_in_a_row_mark_the_player_away():
    state = flip(pairs.new_game(["a", "b"], SEED, 0), "a", 0, 5)      # a's deadline: 25
    late = pairs.advance(state, 25)
    assert (late["open"], late["turn"], late["misses"], late["deadline_at"]) == ([], "b", {"a": 1, "b": 0}, 45)
    with pytest.raises(IllegalMove):   # the clock decided: a's flip at the deadline is too late
        flip(state, "a", 1, 25)
    # Nobody touches the game: turns time out one after another from the moment each was due.
    assert pairs.advance(state, 44.9) == late
    assert pairs.advance(state, 45)["turn"] == "a"
    idle = pairs.advance(state, 25 + 20 * 4)       # a, b, a, b, a have timed out: a three times
    assert (idle["away"], idle["turn"], idle["misses"]) == (["a"], "b", {"a": 3, "b": 2})
    # b plays on alone: a is skipped.
    first, second = two_different(idle)
    alone = pairs.advance(flip(flip(idle, "b", first, 106), "b", second, 107), 110)
    assert (alone["turn"], alone["misses"]["b"]) == ("b", 0)
    returned = pairs.back(alone, "a", 111)
    assert (returned["away"], returned["misses"]["a"]) == ([], 0)
    assert pairs.back(returned, "a", 111) is returned


def test_when_everyone_is_away_the_match_is_abandoned():
    state = pairs.new_game(["a", "b"], SEED, 0)
    ended = pairs.advance(state, 20 * 6)
    assert ended["over"] and ended["outcome"]["reason"] == "ABANDONED" and ended["outcome"]["winners"] == []
    assert ended["deadline_at"] is None and pairs.advance(ended, 10_000) is ended
    with pytest.raises(IllegalMove) as caught:
        flip(ended, "a", 0, 121)
    assert caught.value.why == "OVER"


def test_leaving_passes_the_turn_and_the_last_to_leave_ends_the_match():
    state = flip(pairs.new_game(["a", "b", "c"], SEED, 0), "a", 0, 1)
    without_a = pairs.drop(state, "a", 2)
    assert (without_a["order"], without_a["turn"], without_a["open"], without_a["deadline_at"]) == (["b", "c"], "b", [], 22)
    without_c = pairs.drop(without_a, "c", 3)
    assert (without_c["order"], without_c["turn"], without_c["deadline_at"]) == (["b"], "b", 22)
    assert pairs.drop(without_c, "stranger", 3) is without_c
    ended = pairs.drop(without_c, "b", 4)
    assert ended["over"] and ended["outcome"]["reason"] == "ABANDONED"


def play_out(state, now=0.0, limit=500):
    """Play to the end with a perfect memory of what has been seen, as a table of people would
    slowly manage. Returns (final state, flips made, every state passed through)."""
    seen, flips, states = {}, 0, [state]
    if state["reveal_until"] is not None:              # picked up in the middle of a turn: let it finish
        now = max(now, state["reveal_until"])
    elif state["open"] and not state["over"]:
        state = flip(state, state["turn"], next(cell for cell in range(len(state["board"]))
                                                if cell not in state["matched"] + state["open"]), now)
        now = state["reveal_until"] or now
    while not state["over"]:
        assert flips < limit
        state = pairs.advance(state, now)
        known = [cells for face, cells in ((face, [c for c in cells if c not in state["matched"]])
                                           for face, cells in _by_face(seen).items()) if len(cells) == 2]
        hidden = [cell for cell in range(len(state["board"])) if cell not in state["matched"]]
        first = known[0][0] if known else next((cell for cell in hidden if cell not in seen), hidden[0])
        state = flip(state, state["turn"], first, now)
        seen[first] = pairs.view_for(state, state["turn"])["cards"][first]["f"]
        partner = next((cell for cell, face in seen.items() if face == seen[first] and cell != first
                        and cell not in state["matched"]), None)
        second = partner if partner is not None else next(
            (cell for cell in hidden if cell not in seen and cell != first),
            next(cell for cell in hidden if cell != first))
        now += 0.5
        state = flip(state, state["turn"], second, now)
        if not state["over"] and second in state["open"]:
            seen[second] = pairs.view_for(state, state["turn"])["cards"][second]["f"]
        elif second not in seen:
            seen[second] = seen[first]
        flips += 2
        states.append(state)
        now += pairs.REVEAL_SECONDS
    return state, flips, states


def _by_face(seen):
    grouped = {}
    for cell, face in seen.items():
        grouped.setdefault(face, []).append(cell)
    return grouped


def test_a_whole_game_from_a_fixed_seed():
    final, flips, _ = play_out(pairs.new_game(["a", "b"], SEED, 0))
    outcome = final["outcome"]
    assert outcome["reason"] == "FINISHED" and sum(outcome["scores"].values()) == 8
    assert sorted(final["matched"]) == list(range(16)) and final["turn"] in ("a", "b")
    best = max(outcome["scores"].values())
    assert outcome["winners"] == [player for player in ("a", "b") if outcome["scores"][player] == best]
    assert outcome["turns"] == flips // 2
    view = pairs.view_for(final, "a")
    assert view["over"] and view["turn"] is None and all(card["s"] == "matched" for card in view["cards"])
    # The same seed and the same play: the same game.
    assert play_out(pairs.new_game(["a", "b"], SEED, 0))[0] == final


def test_alone_the_result_is_the_number_of_turns_and_equal_scores_share_the_win():
    final, flips, _ = play_out(pairs.new_game(["solo"], SEED, 0))
    assert final["outcome"]["winners"] == ["solo"] and final["outcome"]["turns"] == flips // 2 >= 8
    state = pairs.new_game(["a", "b"], SEED, 0)
    now = 0
    for index, cells in enumerate(cells_of(state).values()):   # a takes four pairs, then b takes four
        if index == 4:
            first, second = two_different(state)
            state = pairs.advance(flip(flip(state, "a", first, now + 1), "a", second, now + 2), now + 4)
            now += 4
        for cell in cells:
            now += 1
            state = flip(state, state["turn"], cell, now)
    assert state["outcome"]["scores"] == {"a": 4, "b": 4} and state["outcome"]["winners"] == ["a", "b"]


# ---- properties ----

PLAYERS = st.integers(min_value=1, max_value=6).map(lambda count: [f"p{n}" for n in range(count)])
SEEDS = st.integers(min_value=0, max_value=2**128 - 1).map(lambda number: f"{number:032x}")
STEP = st.sampled_from([0.0, 0.3, 1.0, 1.5, 2.0, 7.0, 19.9, 20.0, 21.0, 65.0])
OPERATION = st.one_of(
    st.tuples(st.just("flip"), st.integers(0, 6), st.integers(-2, 21), STEP),
    st.tuples(st.just("turn"), st.just(0), st.integers(0, 19), STEP),      # whoever holds the turn flips
    st.tuples(st.just("wait"), st.just(0), st.just(0), STEP),
    st.tuples(st.just("drop"), st.integers(0, 6), st.just(0), STEP),
    st.tuples(st.just("back"), st.integers(0, 6), st.just(0), STEP),
)
OPERATIONS = st.lists(OPERATION, max_size=60)


def run(players, seed, operations, check=None):
    """Apply the operations with time only moving forward. Returns every state, in order."""
    now, state = 1000.0, pairs.new_game(players, seed, 1000.0)
    states = [state]
    for kind, who, cell, step in operations:
        now += step
        before = copy.deepcopy(state)
        player = state["turn"] if kind == "turn" else f"p{who}"
        try:
            if kind in ("flip", "turn"):
                new = pairs.apply(state, player, {"flip": cell}, now)
            elif kind == "wait":
                new = pairs.advance(state, now)
            elif kind == "drop":
                new = pairs.drop(state, player, now)
            else:
                new = pairs.back(state, player, now)
        except IllegalMove:
            new = pairs.advance(state, now)   # what the service stores after a refused move
            assert state == before, "an illegal move changed the state it was given"
        assert state == before, "a function changed the state it was given"
        if check:
            check(state, new, now)
        state = new
        states.append(state)
    return states


@PROPERTY
@given(PLAYERS, SEEDS, OPERATIONS)
def test_no_view_ever_shows_a_card_that_is_neither_matched_nor_one_of_the_two_open(players, seed, operations):
    for state in run(players, seed, operations):
        assert len(state["open"]) <= 2
        visible = set(state["matched"]) | set(state["open"])
        hidden_faces = {FACES[face] for cell, face in enumerate(state["board"])} - \
                       {FACES[state["board"][cell]] for cell in visible}
        for player in [*players, "stranger"]:
            view = pairs.view_for(state, player)
            for cell, card in enumerate(view["cards"]):
                assert ("f" in card) == (cell in visible)
                if cell in visible:
                    assert card["f"] == FACES[state["board"][cell]]
            text = json.dumps(view, ensure_ascii=False)
            # Searched for the hidden values themselves: a face no visible card has, the seed, the board.
            assert not [face for face in hidden_faces if face in text]
            assert seed not in text and "board" not in view and "seed" not in view
            assert json.dumps(state["board"]) not in text


@PROPERTY
@given(PLAYERS, SEEDS, OPERATIONS)
def test_scores_sum_to_the_matched_pairs_and_every_card_is_matched_once(players, seed, operations):
    previous = None
    for state in run(players, seed, operations):
        matched = state["matched"]
        assert len(matched) % 2 == 0 and len(set(matched)) == len(matched)
        assert all(state["board"][matched[i]] == state["board"][matched[i + 1]] for i in range(0, len(matched), 2))
        assert sum(state["scores"].values()) == len(matched) // 2
        assert set(state["open"]).isdisjoint(matched)
        if previous is not None:
            assert all(state["scores"][player] >= previous["scores"][player] for player in players)   # never fall
            assert state["matched"][:len(previous["matched"])] == previous["matched"]                  # never unmatched
        if not state["over"]:
            assert state["turn"] in state["order"] and state["turn"] not in state["away"]
        else:
            assert state["outcome"]["reason"] in ("FINISHED", "ABANDONED")
            assert (state["outcome"]["reason"] == "FINISHED") == (len(matched) == len(state["board"]))
        previous = state


@PROPERTY
@given(PLAYERS, SEEDS, OPERATIONS)
def test_advance_is_idempotent_and_never_moves_a_deadline_backwards(players, seed, operations):
    def check(state, new, now):
        advanced = pairs.advance(state, now)
        assert pairs.advance(advanced, now) is advanced
        if state["deadline_at"] is not None and advanced["deadline_at"] is not None:
            assert advanced["deadline_at"] >= state["deadline_at"]
        if not advanced["over"]:
            assert advanced["deadline_at"] > now      # nothing is left overdue
        assert pairs.advance(state, now - 5000) is state   # an earlier clock undoes nothing
    run(players, seed, operations, check)


@PROPERTY
@given(PLAYERS, SEEDS, OPERATIONS)
def test_the_same_seed_and_moves_give_the_same_game(players, seed, operations):
    first, second = run(players, seed, operations), run(players, seed, operations)
    assert first == second
    assert [pairs.view_for(state, players[0]) for state in first] == [pairs.view_for(state, players[0]) for state in second]


@PROPERTY
@given(PLAYERS, SEEDS, OPERATIONS)
def test_every_game_ends(players, seed, operations):
    end = 1000.0 + sum(step for _, _, _, step in operations)
    state = pairs.advance(run(players, seed, operations)[-1], end)
    # Left alone, it ends by the clock: each player times out three times at most.
    assert pairs.advance(state, end + pairs.TURN_SECONDS * (pairs.MAX_MISSES * len(players) + 2))["over"]
    # Played on by people who remember what they saw, it ends within a bounded number of flips.
    if not state["over"]:
        for player in list(state["away"]):
            state = pairs.back(state, player, end)
        final, flips, _ = play_out(state, now=end)
        assert final["outcome"]["reason"] == "FINISHED" and flips <= 4 * len(state["board"])


def test_a_six_player_state_stays_small():
    state = pairs.new_game([f"p{n:014d}xx" for n in range(6)], "f" * 32, 1_800_000_000.123)
    final, _, states = play_out(state, now=1_800_000_000.5)
    assert max(len(json.dumps(each)) for each in states) < 2500
