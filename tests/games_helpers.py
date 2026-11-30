"""Shared by the games route, stream and isolation suites."""
import json

from django.test import Client

from api.games.engines.pairs import FACES
from api.games.store import get_store
from tests.factory import access_of, post, scan, scan_and_order

GAMES = "/api/v1/games"


def seat(restaurant, qr_raw=None, key="order-key-one"):
    """A phone that has ordered: its table has an OPEN visit. Returns (client, order)."""
    client = Client()
    return client, scan_and_order(client, restaurant, key=key, qr_raw=qr_raw)


def join_table(restaurant, qr_raw=None):
    """Another phone at a table: it has only scanned."""
    client = Client()
    scan(client, restaurant, qr_raw)
    return client


def act(client, match_id, action, body=None):
    return post(client, f"{GAMES}/matches/{match_id}/{action}", {} if body is None else body)


def stored(match_id):
    return get_store().get(f"g:match:{match_id}")


def start_pairs(*phones):
    """A started match of Pairs between the phones (the first creates it). Returns the first phone's view."""
    created = post(phones[0], f"{GAMES}/matches", {"game": "PAIRS"})
    assert created.status_code == 201, created.content
    match_id = created.json()["match_id"]
    for phone in phones[1:]:
        assert act(phone, match_id, "join").status_code == 200
    started = act(phones[0], match_id, "start")
    assert started.status_code == 200, started.content
    return started.json()


def next_cell(match_id):
    """A legal flip that never misses: the server-side board is read from the store."""
    state = stored(match_id)["state"]
    return next(cell for cell in range(len(state["board"])) if cell not in state["matched"] + state["open"]
                and (not state["open"] or state["board"][cell] == state["board"][state["open"][0]]))


def hidden_values(match_id, restaurant, *phones):
    """Everything about a match that must never reach a client: the seed, the board, the access
    IDs behind the players, the visit and the table. (Faces are checked against what is visible.)"""
    match = stored(match_id)
    state = match["state"] or {}
    values = [str(access_of(phone, restaurant)["id"]) for phone in phones]
    values += [*match["rooms"], str(restaurant.table_id), str(restaurant.tenant_id)]
    if state:
        values += [state["seed"], json.dumps(state["board"]), json.dumps(state["board"], separators=(",", ":"))]
    return values


def hidden_faces(match_id):
    """The faces no card currently shows."""
    state = stored(match_id)["state"]
    visible = {FACES[state["board"][cell]] for cell in state["matched"] + state["open"]}
    return [face for face in FACES if face not in visible]


def assert_nothing_hidden(text, match_id, restaurant, *phones):
    for value in [*hidden_values(match_id, restaurant, *phones), *hidden_faces(match_id)]:
        assert value not in text, f"{value!r} leaked"
