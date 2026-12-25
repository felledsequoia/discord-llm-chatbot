"""Who is an admin: the one answer for every command. [SFT]"""

from __future__ import annotations

import contextlib

import discord

from bot.config import load_config
from bot.utils.logging import get_logger

logger = get_logger(__name__)


# ------------------------------------------------------------------ #
#  Core admin resolution                                                #
# ------------------------------------------------------------------ #


def _get_configured_admin_ids(config: dict | None = None) -> set[int]:
    """Collect all configured admin/owner user IDs from config."""
    if config is None:
        config = load_config()

    ids: set[int] = set()

    # OWNER_IDS
    owner_ids = config.get("OWNER_IDS") or config.get("owner_ids") or []
    if isinstance(owner_ids, str):
        owner_ids = owner_ids.split(",")
    for oid in owner_ids:
        oid_str = str(oid).strip()
        if oid_str:
            with contextlib.suppress(ValueError):
                ids.add(int(oid_str))

    # ALERT_ADMIN_USER_IDS
    alert_admin = config.get("ALERT_ADMIN_USER_IDS") or config.get("alert_admin_user_ids", "")
    if isinstance(alert_admin, str):
        for aid in alert_admin.split(","):
            aid_str = aid.strip()
            if aid_str:
                with contextlib.suppress(ValueError):
                    ids.add(int(aid_str))

    return ids


async def _resolve_bot_owner_ids(bot) -> set[int]:
    """Resolve bot owner IDs from discord client attributes."""
    ids: set[int] = set()

    # owner_ids (application.team owners)
    if hasattr(bot, "owner_ids") and bot.owner_ids:
        ids.update(bot.owner_ids)

    # owner_id (non-team app)
    if hasattr(bot, "owner_id") and bot.owner_id:
        ids.add(bot.owner_id)

    # config fallback
    try:
        config = load_config()
        for oid in _get_configured_admin_ids(config):
            ids.add(oid)
    except (AttributeError, TypeError, ValueError, OSError) as e:
        logger.debug(f"Failed to load configured admin IDs from config: {e}")

    return ids


async def is_admin_user(
    user: discord.abc.User | discord.Member,
    bot,
    *,
    require_guild: bool = False,
) -> bool:
    """Check whether *user* is an admin.

    Supports both **users** (DM context, no guild_permissions) and
    **members** (guild context, has guild_permissions).

    Admin = any of:
    1. User is a bot owner (owner_id / owner_ids)
    2. User ID is in configured admin lists (OWNER_IDS, ALERT_ADMIN_USER_IDS)
    3. User has guild administrator permission (if Member, not require_guild)

    Args:
        user: discord.User or discord.Member
        bot: discord.Bot instance
        require_guild: If True, guild administrator permission is required
            (configured IDs and owners alone are insufficient).

    """
    user_id = user.id

    # Check bot owners
    owner_ids = await _resolve_bot_owner_ids(bot)
    if user_id in owner_ids:
        return True

    # Check configured admin IDs
    try:
        config_ids = _get_configured_admin_ids()
        if user_id in config_ids:
            return True
    except (AttributeError, TypeError, ValueError, OSError) as e:
        logger.debug(f"Failed to check configured admin IDs: {e}")

    # Guild administrator check (Members only)
    if isinstance(user, discord.Member) and user.guild_permissions.administrator:
        return True

    if require_guild:
        # User passed owner/config check but not guild admin
        return False

    return False
