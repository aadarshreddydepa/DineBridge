"""Pure rules for Four in a Row, with rotating turns within each side."""
from copy import deepcopy
from random import Random

ROWS, COLUMNS = 6, 7
MIN_PLAYERS, MAX_PLAYERS = 2, 6
TURN_SECONDS, MAX_MISSES = 20, 3
OTHER = {"A": "B", "B": "A"}
DIRECTIONS = ((0, 1), (1, 0), (1, 1), (1, -1))


class IllegalMove(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


def new_game(players, seed, now):
    order = list(players)
    if not MIN_PLAYERS <= len(order) <= MAX_PLAYERS or len(set(order)) != len(order):
        raise ValueError("Four in a Row takes two to six different players")
    Random(int(seed, 16)).shuffle(order)
    return {
        "grid": [[None] * COLUMNS for _ in range(ROWS)],
        "side_to_move": "A",
        "rotation": {"A": {"players": order[::2], "next": 0}, "B": {"players": order[1::2], "next": 0}},
        "misses": {"A": 0, "B": 0}, "deadline_at": now + TURN_SECONDS,
        "turns": 0, "over": False, "outcome": None,
    }


def _mover(state):
    rotation = state["rotation"][state["side_to_move"]]
    return rotation["players"][rotation["next"]]


def _finish(state, reason, winning_side=None):
    winners = list(state["rotation"][winning_side]["players"]) if winning_side else []
    state.update(over=True, deadline_at=None, outcome={"reason": reason, "winners": winners})


def _pass(state, at):
    side = state["side_to_move"]
    rotation = state["rotation"][side]
    rotation["next"] = (rotation["next"] + 1) % len(rotation["players"])
    state["side_to_move"] = OTHER[side]
    state["deadline_at"] = at + TURN_SECONDS


def _won(grid, row, column, side):
    for dr, dc in DIRECTIONS:
        run = 1
        for direction in (-1, 1):
            r, c = row + dr * direction, column + dc * direction
            while 0 <= r < ROWS and 0 <= c < COLUMNS and grid[r][c] == side:
                run += 1
                r += dr * direction
                c += dc * direction
        if run >= 4:
            return True
    return False


def advance(state, now):
    if state["over"] or now < state["deadline_at"]:
        return state
    new = deepcopy(state)
    while not new["over"] and now >= new["deadline_at"]:
        side = new["side_to_move"]
        new["misses"][side] += 1
        if new["misses"][side] == MAX_MISSES:
            _finish(new, "FORFEIT", OTHER[side])
        else:
            _pass(new, new["deadline_at"])
    return new


def apply(state, player, move, now):
    if not isinstance(move, dict) or set(move) != {"drop"} or type(move["drop"]) is not int:
        raise IllegalMove("BAD_COLUMN")
    column = move["drop"]
    if not 0 <= column < COLUMNS:
        raise IllegalMove("BAD_COLUMN")
    state = advance(state, now)
    if state["over"]:
        raise IllegalMove("MATCH_ENDED")
    if _mover(state) != player:
        raise IllegalMove("NOT_YOUR_TURN")
    if state["grid"][0][column] is not None:
        raise IllegalMove("COLUMN_FULL")

    new = deepcopy(state)
    grid, side = new["grid"], new["side_to_move"]
    row = next(index for index in range(ROWS - 1, -1, -1) if grid[index][column] is None)
    grid[row][column] = side
    new["turns"] += 1
    new["misses"][side] = 0
    if _won(grid, row, column, side):
        _finish(new, "FINISHED", side)
    elif new["turns"] == ROWS * COLUMNS:
        _finish(new, "FINISHED")
    else:
        _pass(new, now)
    return new


def drop(state, player, now):
    if state["over"]:
        return state
    side = next((side for side, rotation in state["rotation"].items() if player in rotation["players"]), None)
    if side is None:
        return state
    new = deepcopy(state)
    rotation = new["rotation"][side]
    index = rotation["players"].index(player)
    rotation["players"].pop(index)
    if not rotation["players"]:
        _finish(new, "FORFEIT", OTHER[side])
        return new
    rotation["next"] = (rotation["next"] - (index < rotation["next"])) % len(rotation["players"])
    if state["side_to_move"] == side and _mover(state) == player:
        new["deadline_at"] = now + TURN_SECONDS
    return new


def back(state, player, now):
    return advance(state, now)


def shift(state, seconds):
    return {**state, "deadline_at": state["deadline_at"] + seconds}


def view_for(state, player):
    your_side = next((side for side, rotation in state["rotation"].items() if player in rotation["players"]), None)
    return {
        "grid": [list(row) for row in state["grid"]],
        "turn": None if state["over"] else _mover(state),
        "side_to_move": None if state["over"] else state["side_to_move"],
        "your_side": your_side,
        "deadline_at": state["deadline_at"],
        "turns": state["turns"],
        "over": state["over"],
        "outcome": deepcopy(state["outcome"]),
    }
