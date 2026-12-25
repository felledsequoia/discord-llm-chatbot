"""How long the bot has been running."""

from __future__ import annotations

import time

import psutil


def uptime_seconds() -> int:
    """Seconds since the bot's process started."""
    return max(0, int(time.time() - psutil.Process().create_time()))


def format_uptime(seconds: int) -> str:
    """The two or three biggest units: "2d 4h 10m", "4h 10m", "10m 5s"."""
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s"
