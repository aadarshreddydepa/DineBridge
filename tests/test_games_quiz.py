from copy import deepcopy

from hypothesis import given, strategies as st
import pytest

from api.games import players
from api.games.content import quiz as content
from api.games.engines import quiz
from tests.factory import enable_games, post
from tests.games_helpers import GAMES, act, join_table, seat, stored


def test_bank_is_varied_and_replays_skip_seen_questions():
    bank = content.bank()
    assert len(bank) >= 300 and len({question.id for question in bank}) == len(bank)
    assert len({question.text for question in bank}) == len(bank)
    assert {question.category for question in bank} == set(content.CATEGORIES)
    for question in bank:
        assert len(question.text) <= 120 and all(len(option) <= 40 for option in question.options)
        assert len(set(question.options)) == 4 and 0 <= question.answer < 4
        assert question.level in content.LEVELS
        assert not any(players.blocked(text) for text in (question.text, *question.options)), question
    first = content.pick(set(), "abc")
    assert [question.level for question in first] == [1, 1, 1, 2, 2, 2, 3]
    assert first == content.pick(set(), "abc")
    watched = {question.id for question in first}
    assert not watched.intersection(question.id for question in content.pick(watched, "abc"))


def _game(*players):
    cards = [{"text": "Only this one is visible" if i == 0 else f"Future text {i}",
              "options": ["A", "B", "C", "D"], "answer": 1} for i in range(7)]
    return quiz.new_game(players, "deadbeef", 100, questions=cards)


def test_answer_privacy_one_attempt_and_exact_speed_edges():
    state = _game("a", "b", "c", "d")
    correct = state["questions"][0]["answer"]
    assert quiz.view_for(state, "a")["question"]["text"] == "Only this one is visible"
    chosen = quiz.apply(state, "a", {"answer": correct}, 105)
    other = quiz.view_for(chosen, "b")
    assert other["your_choice"] is None and other["answered"] == ["a"]
    assert {"correct", "choices", "answer", "questions"}.isdisjoint(other)
    assert "Future text" not in repr(other)
    with pytest.raises(quiz.IllegalMove, match="ALREADY_ANSWERED"):
        quiz.apply(chosen, "a", {"answer": 2}, 107)
    second = quiz.apply(chosen, "b", {"answer": correct}, 110)
    third = quiz.apply(second, "c", {"answer": correct}, 114)
    reveal = quiz.advance(third, 115)
    assert reveal["scores"] == {"a": 15, "b": 12, "c": 10, "d": 0}
    assert quiz.view_for(reveal, "d")["correct"] == correct
    assert state["answers"] == {}
    assert quiz.advance(reveal, 119)["round"] == 1


@given(st.lists(st.integers(min_value=0, max_value=3), min_size=7, max_size=7))
def test_quiz_finishes_and_scores_never_fall(answers):
    match = _game("a")
    for index, answer in enumerate(answers):
        before = deepcopy(match)
        match = quiz.apply(match, "a", {"answer": answer}, match["opened_at"] + 1)
        assert match["phase"] == "REVEAL" and before["answers"] == {}
        assert before["scores"]["a"] <= match["scores"]["a"] <= 15 * (index + 1)
        match = quiz.advance(match, match["deadline_at"])
    assert match["over"] is True and match["round"] == 6 and match["outcome"]["winners"] == ["a"]


def test_two_phones_can_submit_from_the_same_version_and_rematches_use_new_questions(alpha, game_clock):
    enable_games(alpha, games=["QUICK_QUIZ"])
    first, _ = seat(alpha)
    second = join_table(alpha)
    created = post(first, f"{GAMES}/matches", {"game": "QUICK_QUIZ"}).json()
    match_id = created["match_id"]
    assert "quiz_questions" not in created
    assert act(second, match_id, "join").status_code == 200
    started = act(first, match_id, "start").json()
    old_questions = {question["text"] for question in stored(match_id)["state"]["questions"]}
    seq = started["seq"]
    game_clock.tick(1)
    first_move = act(first, match_id, "moves", {"seq": seq, "move": {"round": 1, "answer": 0}})
    assert first_move.status_code == 200 and "correct" not in first_move.json()
    other = second.get(f"{GAMES}/matches/{match_id}").json()
    assert other["your_choice"] is None and "choices" not in other
    second_move = act(second, match_id, "moves", {"seq": seq, "move": {"round": 1, "answer": 1}})
    assert second_move.status_code == 200 and second_move.json()["phase"] == "REVEAL"
    game_clock.tick(4)
    assert act(first, match_id, "moves", {"seq": seq, "move": {"round": 1, "answer": 2}}).json()["code"] == "STALE_SEQ"
    game_clock.tick(150)
    ended = first.get(f"{GAMES}/matches/{match_id}").json()
    assert ended["status"] == "ENDED" and ended["result"]["reason"] == "FINISHED"
    again = post(first, f"{GAMES}/matches", {"game": "QUICK_QUIZ", "again": match_id}).json()
    new_questions = {question["text"] for question in stored(again["match_id"])["quiz_questions"]}
    assert len(new_questions) == 7 and not new_questions & old_questions
