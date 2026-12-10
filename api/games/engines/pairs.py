"""Pairs, the memory game: cards lie face down; turn two; keep the turn on a match.

Pure rules. No Django, no I/O, no clock: every function takes the state and the time and returns a
state. A function never changes the state it is given; when nothing changes it returns that same
object, so `new is old` means "nothing to store".

The board (which face is under which card) and the seed are in the state and nowhere else:
`view_for` is the only thing that may be shown to a player.
"""
import copy
import random

FACES = ["🍎", "🍌", "🍇", "🍉", "🍓", "🍒", "🍍", "🥭", "🥝", "🍋", "🥕", "🌽",
         "🍅", "🥔", "🍄", "🥜", "🍞", "🧀", "🍚", "🍕", "🍩", "🍪", "🍦", "🥥"]
TURN_SECONDS = 20
REVEAL_SECONDS = 1.5
MAX_MISSES = 3      # timeouts in a row before a player is marked away
MIN_PLAYERS, MAX_PLAYERS = 1, 6


class IllegalMove(Exception):
    """A move the rules do not allow now. Nothing has changed."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


def new_game(players, seed, now):
    """A shuffled board for these players (in turn order). seed: hex text, from the system's
    random source; the same seed and moves always give the same game."""
    players = list(players)
    if not MIN_PLAYERS <= len(players) <= MAX_PLAYERS or len(set(players)) != len(players):
        raise ValueError("Pairs is for one to six different players")
    rng = random.Random(int(seed, 16))
    pairs = 8 if len(players) <= 3 else 10
    board = rng.sample(range(len(FACES)), pairs) * 2
    rng.shuffle(board)
    return {"board": board, "matched": [], "open": [], "reveal_until": None, "order": players,
            "turn": players[0], "scores": {player: 0 for player in players},
            "misses": {player: 0 for player in players}, "away": [], "turns": 0,
            "deadline_at": now + TURN_SECONDS, "over": False, "outcome": None, "seed": seed}


def _next(state, after):
    """Who plays after `after`: the next player in order who is not away (possibly `after`
    again), or None when everyone is away."""
    order = state["order"]
    start = order.index(after) + 1 if after in order else 0
    for step in range(len(order)):
        candidate = order[(start + step) % len(order)]
        if candidate not in state["away"]:
            return candidate
    return None


def _finish(state, reason):
    best = max((state["scores"][player] for player in state["order"]), default=0)
    winners = [player for player in state["order"] if state["scores"][player] == best] if reason == "FINISHED" else []
    state.update(over=True, open=[], reveal_until=None, deadline_at=None,
                 outcome={"reason": reason, "winners": winners, "scores": dict(state["scores"]),
                          "turns": state["turns"]})


def _pass(state, at):
    following = _next(state, state["turn"])
    if following is None:
        _finish(state, "ABANDONED")
    else:
        state["turn"] = following
        state["deadline_at"] = at + TURN_SECONDS


def advance(state, now):
    """Apply whatever time has caused: the end of a reveal, turn timeouts. Deadlines chain from the
    moment each was due, not from `now`, so a late call applies every timeout that has passed."""
    new = None
    while True:
        current = new or state
        if current["over"]:
            break
        if current["reveal_until"] is not None:
            if now < current["reveal_until"]:
                break
            new = new or copy.deepcopy(state)
            due = new["reveal_until"]
            new["open"], new["reveal_until"] = [], None
            _pass(new, due)
        elif now >= current["deadline_at"]:
            new = new or copy.deepcopy(state)
            due, player = new["deadline_at"], new["turn"]
            new["open"] = []
            new["misses"][player] += 1
            if new["misses"][player] >= MAX_MISSES:
                new["away"].append(player)
            _pass(new, due)
        else:
            break
    return new or state


def apply(state, player, move, now):
    """The state after `player` makes `move` ({"flip": cell}) at `now`. Raises IllegalMove."""
    state = advance(state, now)
    if state["over"]:
        raise IllegalMove("OVER")
    if player != state["turn"]:
        raise IllegalMove("NOT_YOUR_TURN")
    cell = move.get("flip") if isinstance(move, dict) and set(move) == {"flip"} else None
    if type(cell) is not int or not 0 <= cell < len(state["board"]):
        raise IllegalMove("BAD_MOVE")
    if state["reveal_until"] is not None or len(state["open"]) >= 2:
        raise IllegalMove("WAIT")
    if cell in state["matched"] or cell in state["open"]:
        raise IllegalMove("CARD_TAKEN")
    new = copy.deepcopy(state)
    new["misses"][player] = 0
    new["open"].append(cell)
    if len(new["open"]) == 1:
        new["deadline_at"] = now + TURN_SECONDS
        return new
    first, second = new["open"]
    new["turns"] += 1
    if new["board"][first] == new["board"][second]:
        new["matched"] += [first, second]
        new["open"] = []
        new["scores"][player] += 1
        if len(new["matched"]) == len(new["board"]):
            _finish(new, "FINISHED")
        else:
            new["deadline_at"] = now + TURN_SECONDS
    else:  # both stay face up until the reveal ends; advance then turns them down and passes the turn
        new["reveal_until"] = new["deadline_at"] = now + REVEAL_SECONDS
    return new


def drop(state, player, now):
    """`player` leaves the game. Their score stays in the record; they can no longer win."""
    state = advance(state, now)
    if state["over"] or player not in state["order"]:
        return state
    new = copy.deepcopy(state)
    following = _next(new, player) if new["turn"] == player else new["turn"]
    new["order"].remove(player)
    if player in new["away"]:
        new["away"].remove(player)
    if not new["order"] or following is None or following == player:
        _finish(new, "ABANDONED")
    elif new["turn"] == player:
        new["open"], new["reveal_until"] = [], None
        new["turn"], new["deadline_at"] = following, now + TURN_SECONDS
    return new


def back(state, player, now):
    """`player`, marked away after three timeouts, is here again."""
    state = advance(state, now)
    if state["over"] or player not in state["away"]:
        return state
    new = copy.deepcopy(state)
    new["away"].remove(player)
    new["misses"][player] = 0
    return new


def shift(state, seconds):
    """Preserve the time remaining on both the turn and any visible reveal."""
    return {**state, **{field: state[field] + seconds for field in ("deadline_at", "reveal_until")
                       if state[field] is not None}}


def view_for(state, player):
    """What a player may see: a card's face only if it is matched or one of the open cards. The
    same for every player of the table; the board and the seed never leave the server."""
    matched, face_up = set(state["matched"]), set(state["open"])
    cards = []
    for cell, face in enumerate(state["board"]):
        if cell in matched:
            cards.append({"s": "matched", "f": FACES[face]})
        elif cell in face_up:
            cards.append({"s": "open", "f": FACES[face]})
        else:
            cards.append({"s": "down"})
    return {"cards": cards, "turn": None if state["over"] else state["turn"], "open": list(state["open"]),
            "reveal_until": state["reveal_until"], "deadline_at": state["deadline_at"],
            "scores": dict(state["scores"]), "order": list(state["order"]), "away": list(state["away"]),
            "turns": state["turns"], "over": state["over"], "outcome": copy.deepcopy(state["outcome"])}
