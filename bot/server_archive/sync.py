"""Discord backfill helpers for the raw server archive."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import discord

from .models import (
    ArchiveAttachment,
    ArchiveChannel,
    ArchiveGuild,
    ArchiveMention,
    ArchiveMessage,
    ArchiveMessageBundle,
    ArchiveSyncState,
    ArchiveThread,
    ArchiveUser,
    utc_now_iso,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .store import ServerArchiveStore

    ToBundle = Callable[[Any], ArchiveMessageBundle | None]

logger = logging.getLogger(__name__)

PAGE_SIZE = 100  # what Discord returns per request
# Discord allows a channel five quick requests, then one per second. A reply reads the same channel for its context
# and gives up after 5 s, so a copy takes half of that and leaves the rest. [PA]
PAGE_PAUSE_S = 2.0
CHANNELS_AT_ONCE = 4


def _id(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _avatar_url(author: Any) -> str | None:
    """Return a usable avatar URL for a Discord member/user object, or None."""
    try:
        av = getattr(author, "display_avatar", None) or getattr(author, "avatar", None)
        if av is not None:
            url = getattr(av, "url", None)
            if url:
                return str(url)
        # Fallback: construct CDN default from user_id (no hash needed)
        uid = getattr(author, "id", None)
        if uid is not None:
            index = int(uid) % 6
            return f"https://cdn.discordapp.com/embed/avatars/{index}.png"
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"Avatar URL extraction failed: {exc}")
    return None


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return value.isoformat()
    except Exception:  # noqa: BLE001
        return str(value)


def build_bundle_from_message(message: Any, *, max_message_chars: int = 8000, include_bot_messages: bool = False) -> ArchiveMessageBundle | None:
    guild = getattr(message, "guild", None)
    channel = getattr(message, "channel", None)
    author = getattr(message, "author", None)
    if guild is None or channel is None or author is None:
        return None
    if not include_bot_messages and bool(getattr(author, "bot", False)):
        return None

    guild_id = _id(getattr(guild, "id", None))
    channel_id = _id(getattr(channel, "id", None))
    author_id = _id(getattr(author, "id", None))
    if not guild_id or not channel_id or not author_id:
        return None

    is_thread = hasattr(channel, "parent_id") and getattr(channel, "parent_id", None) is not None
    thread_id = _id(getattr(channel, "id", None)) if is_thread else None
    thread = (
        ArchiveThread(
            thread_id=thread_id or channel_id,
            guild_id=guild_id,
            parent_channel_id=_id(getattr(channel, "parent_id", None)) or channel_id,
            name=str(getattr(channel, "name", "")),
            archived_at=_iso(getattr(channel, "archived_at", None)) or utc_now_iso(),
            last_synced_message_id=None,
            last_synced_at=None,
        )
        if is_thread
        else None
    )

    content = str(getattr(message, "content", "") or "")
    clean_content = str(getattr(message, "clean_content", "") or content)
    if len(content) > max_message_chars:
        content = content[:max_message_chars]
    if len(clean_content) > max_message_chars:
        clean_content = clean_content[:max_message_chars]

    attachments = []
    for index, attachment in enumerate(getattr(message, "attachments", []) or []):
        attachment_id = _id(getattr(attachment, "id", None)) or f"{getattr(message, 'id', 'msg')}:{index}"
        attachments.append(
            ArchiveAttachment(
                attachment_id=attachment_id,
                message_id=_id(getattr(message, "id", None)) or "",
                filename=getattr(attachment, "filename", None),
                content_type=getattr(attachment, "content_type", None),
                size=getattr(attachment, "size", None),
                url=str(getattr(attachment, "url", "") or ""),
                proxy_url=getattr(attachment, "proxy_url", None),
            ),
        )

    mentions = []
    for user in getattr(message, "mentions", []) or []:
        mentioned_user_id = _id(getattr(user, "id", None))
        if mentioned_user_id:
            mentions.append(
                ArchiveMention(
                    message_id=_id(getattr(message, "id", None)) or "",
                    mentioned_user_id=mentioned_user_id,
                ),
            )

    metadata = {
        "channel_type": type(channel).__name__,
        "attachments_count": len(attachments),
        "mentions_count": len(mentions),
        "bot_author": bool(getattr(author, "bot", False)),
        "has_embeds": int(bool(getattr(message, "embeds", []) or [])),
    }
    reference = getattr(message, "reference", None)
    reply_to_message_id = _id(getattr(reference, "message_id", None)) if reference is not None else None

    return ArchiveMessageBundle(
        guild=ArchiveGuild(
            guild_id=guild_id,
            name=str(getattr(guild, "name", "")),
            icon_url=_id(getattr(guild, "icon", None)),
        ),
        channel=ArchiveChannel(
            channel_id=channel_id,
            guild_id=guild_id,
            parent_id=_id(getattr(channel, "parent_id", None)),
            name=str(getattr(channel, "name", "")),
            type=type(channel).__name__,
            archived_at=utc_now_iso(),
            last_synced_message_id=None,
            last_synced_at=None,
        ),
        thread=thread,
        author=ArchiveUser(
            user_id=author_id,
            username=str(getattr(author, "name", None) or getattr(author, "global_name", None) or author_id),
            global_name=getattr(author, "global_name", None),
            display_name=getattr(author, "display_name", None),
            bot=int(bool(getattr(author, "bot", False))),
            avatar=_avatar_url(author),
        ),
        message=ArchiveMessage(
            message_id=_id(getattr(message, "id", None)) or "",
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=thread_id,
            author_id=author_id,
            content=content,
            clean_content=clean_content,
            created_at=_iso(getattr(message, "created_at", None)) or utc_now_iso(),
            edited_at=_iso(getattr(message, "edited_at", None)),
            jump_url=getattr(message, "jump_url", None),
            reply_to_message_id=reply_to_message_id,
            has_attachments=int(bool(attachments)),
            has_embeds=int(bool(getattr(message, "embeds", []) or [])),
            metadata_json=json.dumps(metadata, separators=(",", ":"), sort_keys=True),
        ),
        attachments=tuple(attachments),
        mentions=tuple(mentions),
    )


def _may_read_history(channel: Any) -> bool:
    """Without this right Discord answers with no messages instead of refusing, as if the channel had been emptied. [SFT]"""
    return channel.permissions_for(channel.guild.me).read_message_history


async def _sync_history_scope(
    store: ServerArchiveStore,
    source: Any,
    *,
    guild_id: str,
    channel_id: str,
    thread_id: str | None,
    force: bool,
    to_bundle: ToBundle,
    go: asyncio.Event | None,
) -> int:
    """Make the archive match Discord, from where the last run stopped to now. Returns how many messages were written.

    Stored messages that are gone on Discord, or that no longer belong in the archive, are hidden. [SFT]
    """
    state = await store.get_sync_state(guild_id=guild_id, channel_id=channel_id, thread_id=thread_id)
    if state and state.status == "running" and not force:
        return 0
    last_message_id = None if force or state is None else state.last_message_id
    detail = {"guild_id": guild_id, "channel_id": channel_id, "thread_id": thread_id}
    processed = 0

    async def save(status: str, error: str | None = None) -> None:
        await store.set_sync_state(
            ArchiveSyncState(
                scope_key=f"{guild_id}:{channel_id}:{thread_id or ''}",
                guild_id=guild_id,
                channel_id=channel_id,
                thread_id=thread_id,
                last_message_id=last_message_id,
                last_synced_at=utc_now_iso(),
                status=status,
                error=error,
            ),
        )

    await save("running")
    # What was written before this must turn up below. The minute is for clocks that differ from Discord's.
    asked_at = _iso(discord.utils.utcnow() - timedelta(minutes=1))
    after = discord.Object(int(last_message_id)) if last_message_id else None
    since = _iso(after.created_at) if after else ""
    try:
        if not _may_read_history(source):  # a server can have dozens, and Discord would refuse each at every start [PA]
            await save("permission_error", "read_message_history")
            return 0
        async for page in discord.utils.as_chunks(source.history(after=after, oldest_first=True, limit=None), PAGE_SIZE):
            bundles = [bundle for message in page if (bundle := to_bundle(message)) is not None]
            processed += await store.upsert_bundles(bundles)
            until = _iso(page[-1].created_at)
            await store.hide_others(channel_id, since=since, until=until, keep={bundle.message.message_id for bundle in bundles})
            last_message_id, since = str(page[-1].id), until
            await save("running")
            if len(page) == PAGE_SIZE:  # a shorter page is the last one
                await asyncio.sleep(PAGE_PAUSE_S)
            if go is not None:
                await go.wait()
        if not _may_read_history(source):
            await save("permission_error", "read_message_history")
            return processed
        await store.hide_others(channel_id, since=since, until=asked_at, keep=set())  # nothing came after the last page
        await save("complete")
    except discord.HTTPException as exc:
        logger.warning(
            "Server archive sync skipped due to permission/fetch error",
            extra={"subsys": "server_archive", "event": "archive_sync_permission_error", "detail": {**detail, "error_type": type(exc).__name__}},
        )
        await save("permission_error", type(exc).__name__)
    except Exception as exc:
        logger.exception(
            "Server archive sync failed",
            extra={"subsys": "server_archive", "event": "archive_sync_failed", "detail": {**detail, "error_type": type(exc).__name__}},
        )
        await save("error", type(exc).__name__)
    return processed


async def sync_channel_archive(
    store: ServerArchiveStore,
    channel: Any,
    *,
    force: bool = False,
    to_bundle: ToBundle = build_bundle_from_message,
    go: asyncio.Event | None = None,
) -> int:
    """Copy a channel's or thread's history.

    ``to_bundle`` returns None for messages that do not belong in the archive. While ``go`` is not set, the copy waits.
    """
    guild = getattr(channel, "guild", None)
    if guild is None:
        return 0
    guild_id = _id(getattr(guild, "id", None))
    channel_id = _id(getattr(channel, "id", None))
    if not guild_id or not channel_id:
        return 0
    thread_id = channel_id if getattr(channel, "parent_id", None) is not None else None
    return await _sync_history_scope(
        store,
        channel,
        guild_id=guild_id,
        channel_id=channel_id,
        thread_id=thread_id,
        force=force,
        to_bundle=to_bundle,
        go=go,
    )


def _guild_sync_targets(guild: Any) -> list[Any]:
    """Every channel and active thread with messages, once. discord.py keeps the active threads in ``guild.threads``."""
    targets: list[Any] = []
    seen: set[str] = set()
    for collection_name in ("text_channels", "channels", "threads"):
        for item in list(getattr(guild, collection_name, []) or []):
            item_id = _id(getattr(item, "id", None))
            if item_id and item_id not in seen and hasattr(item, "history"):
                targets.append(item)
                seen.add(item_id)
    return targets


async def sync_guild_archive(
    store: ServerArchiveStore,
    guild: Any,
    *,
    force: bool = False,
    to_bundle: ToBundle = build_bundle_from_message,
    go: asyncio.Event | None = None,
) -> int:
    """Copy every channel and active thread, a few at a time. For ``to_bundle`` and ``go`` see ``sync_channel_archive``."""
    guild_id = _id(getattr(guild, "id", None))
    if not guild_id:
        return 0

    state = await store.get_sync_state(guild_id=guild_id)
    if state and state.status == "running" and not force:
        logger.info(
            "Server archive guild sync already running",
            extra={
                "subsys": "server_archive",
                "event": "archive_guild_sync_running",
                "detail": {"guild_id": guild_id},
            },
        )
        return 0

    targets = _guild_sync_targets(guild)

    await store.set_sync_state(
        ArchiveSyncState(
            scope_key=f"{guild_id}::",
            guild_id=guild_id,
            last_synced_at=utc_now_iso(),
            status="running",
        ),
    )

    semaphore = asyncio.Semaphore(CHANNELS_AT_ONCE)

    async def _run_target(target: Any) -> tuple[int, bool]:
        """How many messages were written, and if all went well."""
        target_id = _id(getattr(target, "id", None))
        async with semaphore:
            try:
                count = await sync_channel_archive(store, target, force=force, to_bundle=to_bundle, go=go)
            except Exception:
                logger.exception(
                    "Server archive target sync failed",
                    extra={"subsys": "server_archive", "event": "archive_target_sync_failed", "detail": {"guild_id": guild_id, "target_id": target_id}},
                )
                return 0, False
        thread_id = target_id if getattr(target, "parent_id", None) is not None else None
        target_state = await store.get_sync_state(guild_id=guild_id, channel_id=target_id, thread_id=thread_id)
        return count, target_state is None or target_state.status in {"complete", "idle"}

    results = await asyncio.gather(*(_run_target(target) for target in targets))
    processed = sum(count for count, _ in results)
    had_errors = not all(went_well for _, went_well in results)

    await store.set_sync_state(
        ArchiveSyncState(
            scope_key=f"{guild_id}::",
            guild_id=guild_id,
            last_synced_at=utc_now_iso(),
            status="complete_with_errors" if had_errors else "complete",
            error="permission_or_fetch_errors" if had_errors else None,
        ),
    )
    return processed
