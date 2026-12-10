"""Two-table quiz scoring, ready-player presence and viewer-specific information."""
from collections import Counter
from copy import deepcopy

from api.games.engines import quiz
from api.games.engines.quiz import IllegalMove

MIN_PLAYERS, MAX_PLAYERS = 1, 8  # per team
REGULATION, MAX_ROUNDS = 5, 8
PRESENCE_SECONDS = 30


def new_game(teams, seed, now, *, questions):
    state = quiz.new_game([teams["A"][0]], seed, now, questions=questions)
    everyone = teams["A"] + teams["B"]
    state.update(teams=teams, order=everyone, scores={"A": 0, "B": 0}, seen=dict.fromkeys(everyone, now),
                 empty_since={}, team_choices={})
    return state


def _team(state, player):
    return next((side for side, members in state["teams"].items() if player in members), None)


def _end(state, reason, winner=None):
    winners = state["teams"][winner] if winner else []
    state.update(over=True, deadline_at=None, outcome={"reason": reason, "winners": winners, "team": winner})


def _reveal(state, at):
    correct = state["questions"][state["round"]]["answer"]
    for side, members in state["teams"].items():
        votes = [vote["choice"] for player, vote in state["answers"].items() if player in members]
        tally = Counter(votes)
        # The chronological order of the accepted votes breaks ties in the count.
        choice = max(tally, key=tally.get) if tally else None
        state["team_choices"][side] = choice
        state["scores"][side] += int(choice == correct)
    state.update(phase="REVEAL", deadline_at=at + quiz.REVEAL_SECONDS)


def _absence(state, side):
    seen = [state["seen"][player] for player in state["teams"][side] if player in state["order"]]
    return max(seen) + PRESENCE_SECONDS if seen else state["empty_since"][side] + PRESENCE_SECONDS


def advance(state, now):
    if state["over"]:
        return state
    absent_at = {side: _absence(state, side) for side in ("A", "B")}
    cutoff = min(absent_at.values())
    if now < min(state["deadline_at"], cutoff):
        return state
    new = deepcopy(state)
    while not new["over"] and min(now, cutoff) >= new["deadline_at"]:
        at = new["deadline_at"]
        if new["phase"] == "QUESTION":
            _reveal(new, at)
            continue
        rounds = new["round"] + 1
        tied = new["scores"]["A"] == new["scores"]["B"]
        if rounds == MAX_ROUNDS or (rounds >= REGULATION and not tied):
            _end(new, "FINISHED", None if tied else max(new["scores"], key=new["scores"].get))
        else:
            new.update(round=rounds, phase="QUESTION", opened_at=at, deadline_at=at + quiz.QUESTION_SECONDS,
                       answers={}, team_choices={})
    if not new["over"] and now >= cutoff:
        absent = [side for side, deadline in absent_at.items() if deadline == cutoff]
        winner = None if len(absent) == 2 else ("B" if absent[0] == "A" else "A")
        _end(new, "FORFEIT" if winner else "ABANDONED", winner)
    return new


def back(state, player, now):
    if state["over"] or player not in state["order"] or now - state["seen"][player] < 5:
        return state
    return {**state, "seen": {**state["seen"], player: now}}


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
    new["seen"][player] = now
    new["answers"][player] = {"choice": move["answer"], "at": now}
    if set(new["order"]) <= new["answers"].keys() and not new["empty_since"]:
        _reveal(new, now)
    return new


def drop(state, player, now):
    if player not in state["order"] or state["over"]:
        return state
    new = deepcopy(state)
    new["order"].remove(player)
    side = _team(new, player)
    if not set(new["teams"][side]).intersection(new["order"]):
        new["empty_since"][side] = now
    return new


def view_for(state, player, side):
    question = state["questions"][state["round"]]
    answers, scores = state["answers"], state["scores"]
    own = state["teams"].get(side, ())
    result = {"round": state["round"] + 1, "rounds": REGULATION if state["round"] < REGULATION else MAX_ROUNDS,
              "phase": state["phase"], "question": {"text": question["text"], "options": question["options"]},
              "your_choice": answers.get(player, {}).get("choice"),
              "answered": [member for member in own if member in answers],
              "choices": {member: answers[member]["choice"] for member in own if member in answers},
              "teams": {team: {"players": len(members), "answered": sum(member in answers for member in members),
                               "score": scores[team]} for team, members in state["teams"].items()},
              "deadline_at": state["deadline_at"], "turns": state["round"] + 1, "over": state["over"],
              "outcome": state["outcome"]}
    if state["phase"] == "REVEAL":
        result.update(correct=question["answer"], team_choices=dict(state["team_choices"]))
    return result
