"""The rules for Quick Quiz. Future questions and other answers stay on the server."""
from copy import deepcopy
from random import Random

MIN_PLAYERS, MAX_PLAYERS = 1, 8
QUESTION_SECONDS, REVEAL_SECONDS = 15, 4


class IllegalMove(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


def new_game(players, seed, now, *, questions):
    if not MIN_PLAYERS <= len(players) <= MAX_PLAYERS or len(set(players)) != len(players) or not questions:
        raise ValueError("Quick Quiz needs questions and one to eight distinct players")
    rng = Random(int(seed, 16))
    cards = []
    for question in questions:
        order = rng.sample(range(4), 4)
        cards.append({"text": question["text"], "options": [question["options"][i] for i in order],
                      "answer": order.index(question["answer"])})
    return {"questions": cards, "round": 0, "phase": "QUESTION", "opened_at": now,
            "deadline_at": now + QUESTION_SECONDS, "answers": {}, "scores": dict.fromkeys(players, 0),
            "order": list(players), "over": False, "outcome": None}


def _end(state, reason):
    high = max((state["scores"][player] for player in state["order"]), default=0)
    winners = [player for player in state["order"] if state["scores"][player] == high] if reason == "FINISHED" else []
    state.update(over=True, deadline_at=None, outcome={"reason": reason, "winners": winners})


def _reveal(state, at):
    correct = state["questions"][state["round"]]["answer"]
    for player, answer in state["answers"].items():
        if answer["choice"] == correct:
            elapsed = answer["at"] - state["opened_at"]
            state["scores"][player] += 10 + (5 if elapsed <= 5 else 2 if elapsed <= 10 else 0)
    state.update(phase="REVEAL", deadline_at=at + REVEAL_SECONDS)


def advance(state, now):
    if state["over"] or now < state["deadline_at"]:
        return state
    new = deepcopy(state)
    while not new["over"] and now >= new["deadline_at"]:
        end_at = new["deadline_at"]
        if new["phase"] == "QUESTION":
            _reveal(new, end_at)
        elif new["round"] + 1 == len(new["questions"]):
            _end(new, "FINISHED")
        else:
            new.update(phase="QUESTION", opened_at=end_at, deadline_at=end_at + QUESTION_SECONDS, answers={})
            new["round"] += 1
    return new


def apply(state, player, move, now):
    if not isinstance(move, dict) or set(move) != {"answer"} or type(move["answer"]) is not int or not 0 <= move["answer"] < 4:
        raise IllegalMove("INVALID_ANSWER")
    if state["over"] or state["phase"] != "QUESTION" or now >= state["deadline_at"]:
        raise IllegalMove("ROUND_CLOSED")
    if player not in state["order"]:
        raise IllegalMove("NOT_PLAYING")
    if player in state["answers"]:
        raise IllegalMove("ALREADY_ANSWERED")
    new = deepcopy(state)
    new["answers"][player] = {"choice": move["answer"], "at": now}
    if set(new["order"]) <= new["answers"].keys():
        _reveal(new, now)
    return new


def drop(state, player, now):
    if state["over"] or player not in state["order"]:
        return state
    new = deepcopy(state)
    new["order"].remove(player)
    if not new["order"]:
        _end(new, "ABANDONED")
    elif new["phase"] == "QUESTION" and set(new["order"]) <= new["answers"].keys():
        _reveal(new, now)
    return new


def back(state, player, now):
    return advance(state, now)


def shift(state, seconds):
    # Answer times are measured against the question's adjusted start.
    return {**state, "opened_at": state["opened_at"] + seconds, "deadline_at": state["deadline_at"] + seconds,
            "answers": {player: {**answer, "at": answer["at"] + seconds} for player, answer in state["answers"].items()}}


def view_for(state, player):
    question = state["questions"][state["round"]]
    answers = state["answers"]
    result = {
        "round": state["round"] + 1, "rounds": len(state["questions"]), "phase": state["phase"],
        "question": {"text": question["text"], "options": list(question["options"])},
        "your_choice": answers.get(player, {}).get("choice"),
        "answered": [member for member in state["order"] if member in answers],
        "deadline_at": state["deadline_at"], "scores": dict(state["scores"]),
        "turns": state["round"] + 1, "over": state["over"], "outcome": deepcopy(state["outcome"]),
    }
    if state["phase"] == "REVEAL":
        result["correct"] = question["answer"]
        result["choices"] = {member: vote["choice"] for member, vote in answers.items() if member in state["order"]}
    return result
