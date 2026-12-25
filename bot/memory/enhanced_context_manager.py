"""Enhanced contextual conversation manager for Discord bot.
Handles multi-user conversation tracking across threads and DMs with privacy controls.
"""

import asyncio
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from itertools import takewhile
from pathlib import Path
from typing import Any

import discord
from cryptography.fernet import Fernet, InvalidToken

from bot.atomic_json import read_json_safe, write_json_atomic, write_text_atomic
from bot.config import load_config as _load_config
from bot.memory.turn_notes import MAX_NOTES_PER_TURN, MAX_NOTE_CHARS, compact_text, extract_urls, normalize_kind
from bot.utils.logging import get_logger

logger = get_logger(__name__)


def _load_int_config(key: str, default: int) -> int:
    """Load an integer config value that respects LOW_RESOURCE_MODE via load_config()."""
    try:
        cfg = _load_config()
        val = cfg.get(key)
        if val is not None:
            return int(val)
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as e:
        logger.debug(f"Failed to load int config {key}: {e}")
    return default


def _load_bool_config(key: str, default: bool) -> bool:
    """Load a bool config value from config dict."""
    try:
        cfg = _load_config()
        val = cfg.get(key)
        if val is not None:
            return bool(val)
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as e:
        logger.debug(f"Failed to load bool config {key}: {e}")
    return default


@dataclass
class MessageEntry:
    """Represents a stored message with all required metadata.

    Identity fields (message_id / referenced_message_id / urls / attachments)
    let later turns resolve "the video attached" or an explicit Discord reply
    to the exact prior turn. ``derived`` carries capped multimodal results
    (transcripts, VL descriptions, extraction text) attached after a
    specialized route runs -- see :mod:`bot.memory.turn_notes`.
    """

    user_id: str
    channel_id: str
    thread_id: str | None
    timestamp: str
    role: str  # 'user' or 'bot'
    content: str
    guild_id: str | None = None
    message_id: str = ""
    referenced_message_id: str | None = None
    author_name: str = ""
    urls: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    derived: list[dict[str, Any]] = field(default_factory=list)
    asker_id: str | None = None  # whom a bot message answers


class EnhancedContextManager:
    """The last messages of every chat, across channels, threads and DMs.

    Reads come from memory. The file is one encrypted block with the opt-outs beside it, and
    never holds DMs. Changes happen between two awaits, so only saving needs a lock.
    """

    def __init__(
        self,
        bot: discord.Client,
        filepath: str = "runtime/enhanced_context.json",
        history_window: int | None = None,
        max_token_limit: int = 4000,
    ) -> None:
        """Initialize the enhanced context manager.

        Args:
            bot: Discord bot instance
            filepath: Path to context storage file
            history_window: Max messages per user/channel (from HISTORY_WINDOW env var)
            max_token_limit: Max tokens for context to avoid prompt bloat

        """
        self.bot = bot
        self.filepath = filepath
        self.history_window = history_window or int(os.getenv("HISTORY_WINDOW", "10"))
        self.max_token_limit = max_token_limit
        self.in_memory_only = os.getenv("IN_MEMORY_CONTEXT_ONLY", "false").lower() == "true"

        # Context trimming limits — respect LOW_RESOURCE_MODE via load_config()
        self.max_chars_per_message = _load_int_config("CONTEXT_MAX_CHARS_PER_MESSAGE", 2000)
        self.max_total_chars = _load_int_config("CONTEXT_MAX_TOTAL_CHARS", 8000)
        self.ignore_continuation_chunks = _load_bool_config("CONTEXT_IGNORE_BOT_CONTINUATION_CHUNKS", True)
        # Override message count cap with config if available
        self.max_messages = _load_int_config("CONTEXT_MAX_MESSAGES", self.history_window)
        self.max_age = timedelta(minutes=_load_int_config("MEM_MAX_AGE_MIN", 240))

        # Storage: {context_key: List[MessageEntry]}
        self.memory: dict[str, list[MessageEntry]] = {}

        # Privacy opt-out tracking: {user_id: bool}
        self.privacy_opt_outs: dict[str, bool] = {}

        # Dirty-flag debounce: append_message() used to do a full-file atomic
        # rewrite + fsync of *every* tracked guild/channel/thread's history on
        # every single message (and again on every bot reply). Reads always come
        # from self.memory in-process, so the write can be deferred to a
        # periodic flush (bot/tasks.py's context_autosave task) and
        # flush-on-shutdown instead of landing synchronously per message. [PA]
        self._dirty = False
        self._saving = asyncio.Lock()

        self._load()
        logger.info(f"✔ Enhanced context manager initialized [history_window={self.history_window}, chats={len(self.memory)}]")

    @cached_property
    def _cipher(self) -> Fernet:
        """The cipher for the file. Its key is made on first use and stays beside the file."""
        key_path = Path(self.filepath).with_suffix(".key")
        if not key_path.exists():
            write_text_atomic(key_path, Fernet.generate_key().decode())
        return Fernet(key_path.read_bytes())

    def _get_context_key(self, message: discord.Message) -> str:
        """Generate context key for message storage."""
        if isinstance(message.channel, discord.DMChannel):
            # By channel, not author: the bot's own replies belong to the same chat.
            return f"dm_{message.channel.id}"
        if hasattr(message.channel, "parent") and message.channel.parent:
            # Thread in a channel
            return f"guild_{message.guild.id}_thread_{message.channel.id}"
        # Regular channel
        return f"guild_{message.guild.id}_channel_{message.channel.id}"

    def _load(self) -> None:
        """Read the file. Opt-outs first: they must hold even when the chats cannot be read."""
        if self.in_memory_only:
            logger.info("Context storage is in-memory only")
            return
        data = read_json_safe(Path(self.filepath), default={})
        self.privacy_opt_outs = data.get("privacy_opt_outs", {})
        if "chats" not in data:
            return
        try:
            chats = json.loads(self._cipher.decrypt(data["chats"]))
            self.memory = {key: [MessageEntry(**entry) for entry in entries] for key, entries in chats.items()}
        except (InvalidToken, OSError, TypeError, ValueError):
            logger.exception("❌ Stored chats cannot be read, starting with none")

    async def _save(self) -> None:
        """Write everything but the DMs. The copy is made before the first await, so it is consistent."""
        chats = {key: [vars(entry) for entry in entries] for key, entries in self.memory.items() if not key.startswith("dm_")}
        opt_outs, text = dict(self.privacy_opt_outs), json.dumps(chats).encode()
        token = await asyncio.to_thread(self._cipher.encrypt, text)
        await write_json_atomic(Path(self.filepath), {"privacy_opt_outs": opt_outs, "chats": token.decode()})

    async def set_privacy_opt_out(self, user_id: str | int, opt_out: bool = True) -> bool:
        """Stop or resume storing someone's messages; stopping also forgets the stored ones.

        In effect at once. Returns whether it is on disk too, and so outlives a restart.
        """
        user_id = str(user_id)
        if opt_out:
            self.privacy_opt_outs[user_id] = True
            self._forget_person(user_id)
        else:
            self.privacy_opt_outs.pop(user_id, None)
        self._dirty = True
        logger.info(f"Privacy opt-out set for user {user_id}: {opt_out}")
        return await self.flush_if_dirty()

    def _forget_person(self, user_id: str) -> None:
        """Drop someone's messages and the bot's answers to them, in every chat."""
        self.memory = {key: kept for key, entries in self.memory.items() if (kept := [entry for entry in entries if user_id not in (entry.user_id, entry.asker_id)])}

    def is_privacy_opted_out(self, user_id: str | int) -> bool:
        """Check if user has opted out of context tracking."""
        return self.privacy_opt_outs.get(str(user_id), False)

    async def append_message(self, message: discord.Message, role: str = "user", *, asker: discord.abc.User | None = None) -> None:
        """Append a message to context storage.

        Args:
            message: Discord message object
            role: 'user' or 'bot'
            asker: Whom a bot message answers; if they opted out, it is not stored either

        """
        if any(person is not None and self.is_privacy_opted_out(person.id) for person in (message.author, asker)):
            logger.debug("Skipping context storage: opted out")
            return

        context_key = self._get_context_key(message)

        # Truncate content to per-message char limit
        raw_content = message.content or ""
        if len(raw_content) > self.max_chars_per_message:
            raw_content = raw_content[: self.max_chars_per_message]

        # Harvest turn identity so later turns can resolve references to
        # this message ("the video", an explicit reply, ...). [REH][IV]
        ref_id: str | None = None
        try:
            ref = getattr(message, "reference", None)
            ref_mid = getattr(ref, "message_id", None) if ref is not None else None
            ref_id = str(ref_mid) if ref_mid is not None else None
        except (AttributeError, TypeError, ValueError):
            ref_id = None
        try:
            author = getattr(message, "author", None)
            author_name = getattr(author, "display_name", None) or getattr(author, "name", "") or ""
        except (AttributeError, TypeError):
            author_name = ""
        try:
            attachment_descs = [
                {
                    "filename": str(getattr(a, "filename", "") or ""),
                    "content_type": str(getattr(a, "content_type", "") or ""),
                    "url": str(getattr(a, "url", "") or ""),
                }
                for a in (getattr(message, "attachments", None) or [])
            ]
        except (AttributeError, TypeError):
            attachment_descs = []

        # Create message entry
        entry = MessageEntry(
            user_id=str(message.author.id),
            channel_id=str(message.channel.id),
            thread_id=str(message.channel.id) if hasattr(message.channel, "parent") and message.channel.parent else None,
            timestamp=message.created_at.isoformat(),
            role=role,
            content=raw_content,
            guild_id=str(message.guild.id) if message.guild else None,
            message_id=str(getattr(message, "id", "") or ""),
            referenced_message_id=ref_id,
            author_name=str(author_name),
            urls=extract_urls(raw_content),
            attachments=attachment_descs,
            asker_id=str(asker.id) if asker else None,
        )

        # Add to memory
        if context_key not in self.memory:
            self.memory[context_key] = []

        self.memory[context_key].append(entry)

        # Trim to history window
        if len(self.memory[context_key]) > self.history_window:
            self.memory[context_key] = self.memory[context_key][-self.history_window :]

        # Mark dirty instead of writing to disk on every message/reply [PA].
        # A periodic task (bot/tasks.py context_autosave) and shutdown both
        # call flush_if_dirty(); in-process reads always hit self.memory
        # directly, so there's no read-consistency gap -- only a bounded
        # window of at-most-N-seconds of context that could be lost on an
        # unclean crash (same tradeoff already accepted for profile autosave).
        if not self.in_memory_only:
            self._dirty = True

        logger.debug(f"✔ Message stored [context={context_key}, role={role}, user={message.author.id}]")

    def resolve_key(self, message: Any) -> str:
        """Public wrapper for context-key resolution (for context builders)."""
        return self._get_context_key(message)

    async def attach_derived_notes(self, message: Any, notes: list[dict[str, Any]] | None) -> bool:
        """Attach capped multimodal results to an already-stored user turn.

        Specialized routes (X/STT, VL, URL extraction, ...) produce their
        understanding *during* dispatch, after ``append_message`` stored the
        raw turn. This is the single shared boundary that joins those results
        back into conversation state -- routes build notes via
        :mod:`bot.memory.turn_notes` and call here. Never raises for a
        missing turn (returns False); never blocks routing on failure. [CA]
        """
        if not notes:
            return False
        try:
            context_key = self._get_context_key(message)
            want_id = str(getattr(message, "id", "") or "")
            want_user = str(getattr(getattr(message, "author", None), "id", "") or "")
        except (AttributeError, TypeError, ValueError):
            return False
        bucket = self.memory.get(context_key)
        if not bucket:
            return False
        target: MessageEntry | None = None
        if want_id:
            for entry in reversed(bucket):
                if entry.message_id == want_id:
                    target = entry
                    break
        if target is None and want_user:
            for entry in reversed(bucket):
                if entry.role == "user" and entry.user_id == want_user:
                    target = entry
                    break
        if target is None:
            return False
        room = max(0, MAX_NOTES_PER_TURN() - len(target.derived))
        kept = 0
        for note in (notes or [])[:room]:
            try:
                text = compact_text(str((note or {}).get("text", "")), MAX_NOTE_CHARS())
            except (AttributeError, TypeError, ValueError):
                continue
            if not text:
                continue
            target.derived.append(
                {
                    "kind": normalize_kind((note or {}).get("kind")),
                    "label": str((note or {}).get("label", "") or "")[:300],
                    "text": text,
                    "chars": len(text),
                }
            )
            kept += 1
        if kept and not self.in_memory_only:
            self._dirty = True
        return kept > 0

    def get_turn_by_message_id(self, message_id: Any, context_key: str | None = None) -> dict[str, Any] | None:
        """Exact turn lookup by Discord message ID (identity beats embeddings).

        Scans a single channel bucket when ``context_key`` is given, else all
        buckets. Bounded: at most ``history_window`` entries per bucket. [PA]
        """
        want = str(message_id or "")
        if not want:
            return None
        buckets = [context_key] if context_key else list(self.memory.keys())
        for key in buckets:
            for entry in reversed(self.memory.get(key, [])):
                if entry.message_id == want:
                    return asdict(entry)
        return None

    def get_media_notes_for(self, message_ids: list[Any], context_key: str | None = None) -> dict[str, str]:
        """Plaintext derived-note snippets keyed by Discord message ID.

        Used by local context builders (thread tail, reply chains) to render
        multimodal results under the raw message text they already include.
        Bounded per note so builders stay within their char caps. [PA]
        """
        out: dict[str, str] = {}
        for mid in message_ids or []:
            turn = self.get_turn_by_message_id(mid, context_key)
            if not turn or not turn["derived"]:
                continue
            lines = []
            for note in turn["derived"]:
                snippet = str(note.get("text", "") or "")
                if len(snippet) > 800:
                    snippet = snippet[:800] + "…"
                label = str(note.get("label", "") or "").strip()
                lines.append(f"[media {note.get('kind', '')}{' ' + label if label else ''}] {snippet}".strip())
            if lines:
                out[str(mid)] = "\n".join(lines)
        return out

    def count_derived(self, entries: list[MessageEntry]) -> tuple[int, list[str]]:
        """Count derived notes (and their kinds) across history entries for telemetry."""
        total = 0
        kinds: list[str] = []
        try:
            for entry in entries or []:
                for note in entry.derived or []:
                    total += 1
                    kind = str((note or {}).get("kind", "") or "")
                    if kind and kind not in kinds:
                        kinds.append(kind)
        except (AttributeError, TypeError):
            pass
        return total, kinds

    async def flush_if_dirty(self) -> bool:
        """Persist to disk if there are unsaved changes; no-op otherwise.

        Returns:
            True if a save was performed, False if there was nothing to flush or it failed.

        """
        if not self._dirty or self.in_memory_only:
            return False
        async with self._saving:  # one at a time, or an older copy could land last
            self._dirty, saved = False, False
            try:
                await self._save()
                saved = True
            except (OSError, TypeError, ValueError):
                logger.exception("Failed to save context, will try again")
            finally:  # also when cancelled: the change is still owed
                self._dirty = self._dirty or not saved
        return saved

    def _estimate_token_count(self, text: str) -> int:
        """Rough token count estimation (1 token ≈ 4 characters)."""
        return len(text) // 4

    def _get_recent_participants(self, context_key: str, lookback_messages: int = 20) -> set[str]:
        """Get users who recently participated in a conversation."""
        if context_key not in self.memory:
            return set()

        recent_messages = self.memory[context_key][-lookback_messages:]
        return {entry.user_id for entry in recent_messages}

    def get_context_for_user(self, message: discord.Message, include_cross_user: bool = True) -> list[MessageEntry]:
        """Get conversation context for a specific user, optionally including cross-user context.

        Turns older than ``MEM_MAX_AGE_MIN`` are left out: a topic from days ago gets dragged
        into a plain "what do you think", even when the model is told how old it is.

        Args:
            message: Discord message to get context for
            include_cross_user: Whether to include other users' messages in shared channels

        Returns:
            List of MessageEntry objects

        """
        context_key = self._get_context_key(message)

        if context_key not in self.memory:
            return []

        all_messages = [entry for entry in self.memory[context_key] if self._is_recent(entry, message.created_at)]

        if not include_cross_user or isinstance(message.channel, discord.DMChannel):
            # DM or user requested no cross-user context
            user_messages = [entry for entry in all_messages if entry.user_id == str(message.author.id) or entry.role == "bot"]
            return user_messages[-self.history_window :]

        # For shared channels/threads, include recent cross-user context
        recent_participants = self._get_recent_participants(context_key)

        # Filter messages from recent participants and bot
        relevant_messages = [entry for entry in all_messages if (entry.user_id in recent_participants or entry.role == "bot") and not self.is_privacy_opted_out(entry.user_id)]

        return relevant_messages[-self.history_window :]

    def history_before(self, message: discord.Message) -> str:
        """The stored chat leading up to ``message``, then who is asking now; "" when there is none.

        ``message`` is stored before its reply is written, so reading stops there: what others
        say meanwhile is not part of the question. Without the last line the model picks the
        wrong person for "my" when several are talking.
        """
        earlier = takewhile(lambda entry: entry.message_id != str(message.id), self.get_context_for_user(message))
        history = self.format_context_string(list(earlier))
        return f"{history}\n(The message below is from {self._name_of(message.author.id)}.)" if history else ""

    def _is_recent(self, entry: MessageEntry, now: datetime) -> bool:
        """Whether a stored turn is young enough to belong to the running chat."""
        try:
            return now - datetime.fromisoformat(entry.timestamp) <= self.max_age
        except (TypeError, ValueError):
            return True  # unreadable time: keep it, as the other context collectors do

    def _name_of(self, user_id: str | int) -> str:
        """The name history lines use for a person."""
        try:
            user = self.bot.get_user(int(user_id))
            return user.display_name if user else f"User({user_id})"
        except (ValueError, AttributeError, TypeError):
            return f"User({user_id})"

    def format_context_string(self, entries: list[MessageEntry], max_tokens: int | None = None) -> str:
        """Format context entries into a conversation string.

        Args:
            entries: List of MessageEntry objects
            max_tokens: Maximum tokens to include (uses self.max_token_limit if None)

        Returns:
            Formatted context string

        """
        if not entries:
            return ""

        max_tokens = max_tokens or self.max_token_limit
        lines = []
        total_tokens = 0
        total_chars = 0

        derived_texts: dict[int, list[str]] = {}
        for idx, entry in enumerate(entries):
            note_lines: list[str] = []
            for note in entry.derived or []:
                snippet = str((note or {}).get("text", "") or "")
                if not snippet.strip():
                    continue
                if len(snippet) > 800:
                    snippet = snippet[:800] + "…"
                label = str((note or {}).get("label", "") or "").strip()
                kind = str((note or {}).get("kind", "") or "").strip()
                note_lines.append(f"/media [{kind}{' ' + label if label else ''}]: {snippet}".strip())
                if len(note_lines) >= MAX_NOTES_PER_TURN():
                    break
            if note_lines:
                derived_texts[idx] = note_lines

        # Filter continuation chunks
        filtered = []
        for idx, entry in enumerate(entries):
            content = entry.content
            if not content.strip() and idx not in derived_texts:
                continue  # a picture or voice note without text: nothing to show
            if self.ignore_continuation_chunks:
                stripped = content.strip()
                if stripped in ("...", "…", "more", "**(continues)**", "(more)", "more..."):
                    continue
            filtered.append((idx, entry, content))

        # Process entries in reverse to prioritize recent messages
        for idx, entry, content in reversed(filtered):
            try:
                # Format line
                if entry.role == "bot":
                    line = f"[bot]: {content}"
                else:
                    line = f"[{self._name_of(entry.user_id)}]: {content}"

                # Append derived multimodal notes for this turn (transcripts,
                # VL descriptions, extraction text) so later turns can refer
                # back to media the bot already perceived. [REH]
                for note_line in derived_texts.get(idx, []):
                    line = f"{line}\n  {note_line}"

                # Check token limit
                line_tokens = self._estimate_token_count(line)
                if total_tokens + line_tokens > max_tokens and lines:
                    logger.debug(f"Context truncated at {total_tokens} tokens")
                    break

                # Check total char limit
                line_chars = len(line)
                if total_chars + line_chars > self.max_total_chars and lines:
                    logger.debug(f"Context truncated at {total_chars} total chars")
                    break

                lines.append(line)
                total_tokens += line_tokens
                total_chars += line_chars

            except Exception as e:
                logger.exception(f"❌ Error formatting context entry: {e}")
                continue

        # Reverse back to chronological order
        return "\n".join(reversed(lines))

    async def reset_context(self, message: discord.Message) -> None:
        """Forget the stored chat of this channel, thread or DM."""
        self.memory.pop(self._get_context_key(message), None)
        self._dirty = True
        await self.flush_if_dirty()

    def count_stored(self, message: discord.Message) -> tuple[int, int]:
        """How many messages of this chat are stored, and how many of them are from the asker."""
        entries = self.memory.get(self._get_context_key(message), [])
        return len(entries), sum(entry.user_id == str(message.author.id) for entry in entries)
