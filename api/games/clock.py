"""The one place game code reads the time, so tests can move it (the `game_clock` fixture)."""
import time


def now():
    """Seconds since the epoch, as the server sees it. A client's clock decides nothing."""
    return time.time()
