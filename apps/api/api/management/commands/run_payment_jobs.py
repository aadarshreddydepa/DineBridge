"""Django command entry point for payment reconciliation."""
from apps.worker.payments import Command

__all__ = ["Command"]
