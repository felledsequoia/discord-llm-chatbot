import contextlib
import json
import logging
import logging.handlers
import os
import queue
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import quote

from rich.logging import RichHandler

# Rotation policy for the JSONL sink [CMV][PA]. Same defaults the (dead) constants in
# bot/janitor.py used to document but never applied -- this is now the one place that
# actually rotates the live file, via stdlib RotatingFileHandler (cheap rename, not a
# copy+truncate). janitor.py's compress/prune sweep picks up the rotated *.jsonl.N files.
LOG_ROTATION_SIZE_MB = int(os.getenv("LOG_ROTATION_SIZE_MB", "50"))
LOG_ROTATION_BACKUPS = int(os.getenv("LOG_ROTATION_BACKUPS", "5"))

# Module-level handle so shutdown can stop the background flush thread cleanly.
_queue_listener: "logging.handlers.QueueListener | None" = None


class LevelIconFilter(logging.Filter):
    """Adds a level icon to each record for console output."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.CRITICAL or record.levelno >= logging.ERROR:
            record.level_icon = "✖"
        elif record.levelno >= logging.WARNING:
            record.level_icon = "⚠"
        elif record.levelno >= logging.INFO:
            record.level_icon = "✔"
        else:
            record.level_icon = "ℹ"
        return True


# discord.py logs *every* transient gateway reconnect via _log.exception()
# (discord/client.py: "Attempting a reconnect in %.2fs") at ERROR-with-traceback,
# even though its own loop immediately retries and self-heals on the next attempt.
# Fatal cases (bad token, 4014 privileged intents, non-1000 close codes) are raised
# before that log call, so demoting *only* this record to a one-line WARNING keeps
# real gateway failures loud while stopping benign network blips from crying wolf
# on the ✖ ERROR channel [REH][CSD].
_RECONNECT_NOISE_PREFIX = "Attempting a reconnect"


class ReconnectNoiseFilter(logging.Filter):
    """Demote discord.py's self-healing gateway-reconnect tracebacks to WARNING.

    Stripping exc_info on every single attempt previously threw away the one
    piece of evidence that would explain WHY a reconnect loop never recovers
    (bad token refresh, DNS failure, a specific non-fatal close code, etc.) --
    a prolonged outage left 100+ near-identical "Attempting a reconnect" lines
    with no diagnosable cause. Keep the real traceback on the first occurrence
    and periodically thereafter so a stuck-forever loop is still root-causable
    from logs alone. [REH][CSD]
    """

    _SAMPLE_EVERY = 20

    def __init__(self) -> None:
        super().__init__()
        self._count = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "discord.client" and record.levelno >= logging.ERROR and isinstance(record.msg, str) and record.msg.startswith(_RECONNECT_NOISE_PREFIX):
            self._count += 1
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
            if self._count % self._SAMPLE_EVERY != 1:
                record.exc_info = None
                record.exc_text = None
        return True


class JsonlFormatter(logging.Formatter):
    """Structured JSONL formatter with a frozen key set."""

    KEYS = (
        "ts",
        "level",
        "name",
        "subsys",
        "guild_id",
        "user_id",
        "msg_id",
        "event",
        "detail",
    )

    def format(self, record: logging.LogRecord) -> str:
        # Local time with millisecond precision
        ts = datetime.fromtimestamp(record.created, tz=UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

        # Detail prefers explicit record.detail; otherwise message
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            message = str(getattr(record, "msg", ""))

        detail: Any = getattr(record, "detail", None)
        if detail is None:
            detail = message

        payload: dict[str, Any] = {
            "ts": ts,
            "level": record.levelname,
            "name": record.name,
            "subsys": getattr(record, "subsys", None),
            "guild_id": getattr(record, "guild_id", None),
            "user_id": getattr(record, "user_id", None),
            "msg_id": getattr(record, "msg_id", None),
            "event": getattr(record, "event", None),
            "detail": detail,
        }

        # Drop None keys; preserve order of KEYS
        obj = {k: payload[k] for k in self.KEYS if payload.get(k) is not None}
        return json.dumps(obj, ensure_ascii=False)


def _ensure_dir(p: Path) -> None:
    with contextlib.suppress(Exception):
        p.parent.mkdir(parents=True, exist_ok=True)


def init_logging() -> None:
    """Configure dual-sink logging: Rich console + JSONL file (enforced).

    Both sinks are driven off a background QueueListener thread instead of being
    attached to the root logger directly [PA]. Every call site's logger.info()/debug()
    only does an in-memory queue.put() -- the per-record flush()/write(2) syscall that
    logging.FileHandler.emit() forces happens on the listener thread, off the hot
    request path. This does not change *what* gets logged, only when the physical
    write happens; both handlers are still constructed and active, satisfying the
    mandatory dual-sink enforcement below.
    """
    global _queue_listener

    level = os.getenv("LOG_LEVEL", "INFO").upper()
    jsonl_path = Path(os.getenv("LOG_JSONL_PATH", "logs/bot.jsonl"))
    _ensure_dir(jsonl_path)

    root = logging.getLogger()
    root.setLevel(level)

    # Stop any previously-running listener thread before reconfiguring (reload-safe).
    if _queue_listener is not None:
        with contextlib.suppress(Exception):
            _queue_listener.stop()
        _queue_listener = None

    # Clear to avoid duplicates on reload
    if root.hasHandlers():
        root.handlers.clear()

    # Pretty console sink
    # No Rich tracebacks: they can show local variables, and `config` holds every key. The queue
    # below turns a traceback into plain text before it gets here anyway. [SFT]
    pretty = RichHandler(
        show_path=False,
        show_time=True,
        enable_link_path=False,
        log_time_format="%Y-%m-%d %H:%M:%S.%f",
    )
    pretty.set_name("pretty_handler")
    pretty.addFilter(LevelIconFilter())
    pretty.setFormatter(logging.Formatter(fmt="%(level_icon)s %(message)s"))

    # JSONL sink -- rotates at LOG_ROTATION_SIZE_MB instead of growing unbounded [PA].
    jsonl = logging.handlers.RotatingFileHandler(
        str(jsonl_path),
        maxBytes=LOG_ROTATION_SIZE_MB * 1024 * 1024,
        backupCount=LOG_ROTATION_BACKUPS,
        encoding="utf-8",
    )
    jsonl.set_name("jsonl_handler")
    jsonl.setFormatter(JsonlFormatter())

    # Attach sensitive data scrubber to handlers
    pretty.addFilter(SensitiveDataFilter())
    jsonl.addFilter(SensitiveDataFilter())

    # Route both real handlers through a background listener thread so emit() from
    # any coroutine is a cheap queue.put_nowait() -- the flush()/write(2) syscall for
    # each handler happens on the listener thread instead of the caller's.
    log_queue: queue.SimpleQueue = queue.SimpleQueue()
    queue_handler = logging.handlers.QueueHandler(log_queue)
    queue_handler.set_name("queue_handler")

    logging.basicConfig(handlers=[queue_handler], level=level, force=True, format="%(message)s")

    _queue_listener = logging.handlers.QueueListener(log_queue, pretty, jsonl, respect_handler_level=True)
    _queue_listener.start()

    # Enforce exactly the two sinks are present (now behind the queue listener,
    # not attached directly to the root logger).
    names = sorted(h.get_name() for h in _queue_listener.handlers)
    if names != ["jsonl_handler", "pretty_handler"]:
        try:
            sys.stderr.write(f"[logging-enforcer] expected pretty_handler + jsonl_handler, got {names}\n")
            sys.stderr.flush()
        finally:
            logging.shutdown()
            sys.exit(2)

    # Tame noisy third-party libraries unless explicitly overridden [REH]
    try:
        third_party_level = os.getenv("THIRD_PARTY_LOG_LEVEL", "WARNING").upper()
        for name in ("openai", "httpx", "aiohttp", "urllib3"):
            logging.getLogger(name).setLevel(third_party_level)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug(f"third-party log level set failed: {exc}")

    # Quiet discord.py's self-healing reconnect tracebacks. Attached to the logger
    # (not the sinks) so it runs before LevelIconFilter -> the icon reflects the
    # downgraded WARNING level. Leave the logger at INFO so genuine gateway events
    # still surface [REH].
    logging.getLogger("discord.client").addFilter(ReconnectNoiseFilter())

    logging.getLogger(__name__).info("✔ Logging initialized (dual-sink)", extra={"subsys": "logging"})


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def shutdown_logging_and_exit(exit_code: int) -> NoReturn:
    global _queue_listener
    try:
        logging.getLogger(__name__).info("Shutting down", extra={"subsys": "logging"})
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug(f"shutdown log failed: {exc}")
    finally:
        try:
            if _queue_listener is not None:
                with contextlib.suppress(Exception):
                    _queue_listener.stop()  # flushes any queued records before returning
                _queue_listener = None
            cleanup_rich_handlers()
            logging.shutdown()
        finally:
            sys.exit(exit_code)


def cleanup_rich_handlers() -> None:
    try:
        root = logging.getLogger()
        candidates = list(root.handlers)
        if _queue_listener is not None:
            candidates.extend(_queue_listener.handlers)
        for h in candidates:
            if isinstance(h, RichHandler):
                try:
                    h.rich_tracebacks = False
                    h.close()
                except Exception as exc:  # noqa: BLE001
                    logging.getLogger(__name__).debug(f"RichHandler cleanup failed: {exc}")
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug(f"RichHandler cleanup outer failed: {exc}")


# A setting holds a secret when its name ends like this, so a new provider needs no entry here. [SFT]
_SECRET_NAME_RE = re.compile(r"(?:^|_)(?:KEY|TOKEN|SECRET|PASSWORD|COOKIES|AUTHORIZATION)$")
_SECRET_FIELDS = frozenset({"api_key", "authorization", "bearer", "password", "secret", "token"})

# Shorter values ("none", "false") would blank out ordinary words. [CMV]
_MIN_SECRET_LENGTH = 6

_REDACTED = "[REDACTED]"

# Taken from the environment once: scanning it for every log line would be slow. [PA]
_secret_values: list[str] | None = None


def is_secret_name(name: str) -> bool:
    """Does a setting or log field with this name hold a secret?"""
    return name in _SECRET_FIELDS or _SECRET_NAME_RE.search(name) is not None


def refresh_secret_cache() -> None:
    """Take the secrets from the environment again. Call it whenever .env was applied. [SFT]"""
    global _secret_values
    values = {value for name, value in os.environ.items() if _SECRET_NAME_RE.search(name) and len(value) >= _MIN_SECRET_LENGTH}
    values |= {quote(value, safe="") for value in values}  # as they look inside a web address
    _secret_values = sorted(values, key=len, reverse=True)  # longest first, so no tail stays behind


def redact_sensitive_values(text: str) -> str:
    """The text with every secret from the environment replaced by '[REDACTED]'. [SFT]"""
    if _secret_values is None:
        refresh_secret_cache()
    for value in _secret_values or ():
        text = text.replace(value, _REDACTED)
    return text


def _without_secrets(value: Any) -> Any:
    """A clean copy. The original stays as it is: the caller may still be using it."""
    if isinstance(value, str):
        return redact_sensitive_values(value)
    if isinstance(value, dict):
        return {k: _REDACTED if v and isinstance(v, str) and is_secret_name(str(k)) else _without_secrets(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_secrets(v) for v in value]
    return value


class SensitiveDataFilter(logging.Filter):
    """Takes secrets out of all that a sink writes: the text with its traceback, the event and the detail. [SFT]"""

    def filter(self, record: logging.LogRecord) -> bool:
        with contextlib.suppress(Exception):  # a broken record must not stop logging [REH]
            record.msg, record.args = redact_sensitive_values(record.getMessage()), None
            for field in ("event", "detail"):
                if hasattr(record, field):
                    setattr(record, field, _without_secrets(getattr(record, field)))
        return True
