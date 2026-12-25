"""Counters for operators. `bot/core/bot.py` picks the provider and defines every counter."""

from .null_metrics import NoopMetrics as NullMetrics

__all__ = ["NullMetrics"]
