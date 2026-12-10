"""Deliver outbox events to Redis until stopped. Connects as dinebridge_worker (WORKER_DB_*)."""
import signal
import threading
from pathlib import Path

import redis
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from redis.backoff import NoBackoff
from redis.retry import Retry

from api import outbox

# The Compose health check looks at this file's age.
ALIVE_FILE = Path("/tmp/outbox.alive")


def redis_client():
    # No retries inside redis-py (its default is three, with backoff): a publish runs inside the
    # delivery transaction, which should hold its row locks for the socket timeouts at most. The
    # outbox retries by itself.
    return redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2,
                                retry=Retry(NoBackoff(), 0))


class Command(BaseCommand):
    help = "Publish pending outbox events to Redis (long-running)"

    def handle(self, *args, **options):
        if not settings.REDIS_URL:
            raise CommandError("REDIS_URL is required: the worker publishes events to Redis.")
        client = redis_client()
        stop = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
        outbox.run(client.publish, stop.is_set, alive=ALIVE_FILE.touch)
