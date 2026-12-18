"""Django command entry point for the outbox worker."""
from apps.worker.outbox import Command, redis_client

__all__ = ["Command", "redis_client"]
