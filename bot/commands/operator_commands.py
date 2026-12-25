from __future__ import annotations

import os

import discord
import psutil
from discord.ext import commands

from bot.capability_card import build_help_embed
from bot.maintenance.diagnostics import get_storage_status
from bot.memory.service import get_memory_service
from bot.metrics import get_degraded_reasons, is_degraded_mode
from bot.server_features import FEATURE_DEFAULTS, feature_status_emoji, feature_status_label, get_server_feature_toggles, normalize_feature_name, set_server_feature_toggle
from bot.stt import stt_manager
from bot.utils.logging import get_logger
from bot.utils.playwright_helpers import _pw_server_url, get_playwright_health
from bot.utils.uptime import format_uptime, uptime_seconds

logger = get_logger(__name__)


class OperatorCommands(commands.Cog):
    """Operator-facing help, health, and feature toggle commands."""

    def __init__(self, bot) -> None:
        self.bot = bot

    @commands.command(name="help", aliases=["capabilities", "capability"])
    async def help_command(self, ctx: commands.Context) -> None:
        """Show the static capability card."""
        await ctx.reply(embed=build_help_embed(), mention_author=False)

    @commands.command(name="status")
    @commands.has_permissions(administrator=True)
    async def status_command(self, ctx: commands.Context) -> None:
        """Show a lightweight operator health summary."""
        try:
            embed = await self._build_status_embed(ctx)
            await ctx.reply(embed=embed, mention_author=False)
        except commands.MissingPermissions:
            await ctx.reply(
                "❌ You need administrator permissions to view bot status.",
                mention_author=False,
            )
        except Exception as exc:
            logger.error("status command failed: %s", exc, exc_info=True)
            await ctx.reply("❌ Failed to build status summary.", mention_author=False)

    @commands.command(name="feature", aliases=["toggle-feature", "toggle_feature"])
    @commands.cooldown(2, 300, type=commands.BucketType.user)
    @commands.has_permissions(administrator=True)
    async def feature_command(self, ctx: commands.Context, name: str = "", setting: str = "") -> None:
        """Toggle a per-server feature flag on or off."""
        _feature_list = ", ".join(sorted(FEATURE_DEFAULTS))
        _usage = f"Usage: `!feature <{_feature_list}> <on|off>`"
        try:
            if not name:
                await ctx.reply(_usage, mention_author=False)
                return

            if not setting:
                await ctx.reply(_usage, mention_author=False)
                return

            normalized = normalize_feature_name(name)
            if normalized not in FEATURE_DEFAULTS:
                await ctx.reply(
                    f"❌ Unknown feature. Try: {_feature_list}.",
                    mention_author=False,
                )
                return

            setting_norm = setting.strip().lower()
            if setting_norm not in {
                "on",
                "off",
                "enable",
                "disable",
                "enabled",
                "disabled",
            }:
                await ctx.reply("❌ Setting must be `on` or `off`.", mention_author=False)
                return

            enabled = setting_norm in {"on", "enable", "enabled"}
            if ctx.guild is None:
                await ctx.reply("❌ Feature toggles require a server context.", mention_author=False)
                return

            set_server_feature_toggle(ctx.guild.id, normalized, enabled)
            state = feature_status_label(enabled)
            await ctx.reply(
                f"{feature_status_emoji(enabled)} `{normalized}` is now {state} for this server.",
                mention_author=False,
            )
            logger.info(
                "feature.toggle | guild=%s feature=%s enabled=%s",
                ctx.guild.id,
                normalized,
                enabled,
            )
        except commands.MissingPermissions:
            await ctx.reply(
                "❌ You need administrator permissions to toggle features.",
                mention_author=False,
            )
        except Exception as exc:
            logger.error("feature command failed: %s", exc, exc_info=True)
            await ctx.reply("❌ Failed to update feature toggle.", mention_author=False)

    async def _build_status_embed(self, ctx: commands.Context) -> discord.Embed:
        guild_id = getattr(ctx.guild, "id", None)
        toggles = get_server_feature_toggles(guild_id) if guild_id else dict(FEATURE_DEFAULTS)
        config = getattr(self.bot, "config", None) or {}
        degraded = "; ".join(get_degraded_reasons()) or "yes" if is_degraded_mode() else ""

        embed = discord.Embed(
            title="🩺 Bot Status",
            color=discord.Color.red() if degraded else discord.Color.green(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Uptime", value=format_uptime(uptime_seconds()))
        embed.add_field(name="Text backend", value=f"{config.get('TEXT_BACKEND')} ({config.get('OPENAI_TEXT_MODEL')})")
        embed.add_field(name="RAM", value=f"{psutil.Process().memory_info().rss / 2**20:.0f} MB")
        if degraded:
            embed.add_field(name="Degraded", value=f"⚠️ {degraded}"[:1024], inline=False)

        def line(name: str, enabled: bool, detail: str) -> None:
            embed.add_field(name=name, value=f"{feature_status_emoji(enabled)} {feature_status_label(enabled)}; {detail}"[:1024], inline=False)

        line("Vision", toggles.get("vision", True), self._vision_detail())
        line("Memory", toggles.get("memory", True), await self._memory_detail())
        line("RAG", toggles.get("rag", True) and os.getenv("ENABLE_RAG", "true").lower() == "true", f"embedding model {os.getenv('RAG_EMBEDDING_MODEL_NAME', 'default')}")
        stt = stt_manager.get_status()
        line("STT", toggles.get("stt", True), f"model={stt['model']}; available={stt['available']}; in memory={stt['in_memory']}")
        line("TTS", toggles.get("tts", True), self._tts_detail())
        line("Web pages", toggles.get("web_extraction", True), self._browser_detail())
        embed.add_field(name="Running jobs", value=str(len(self.bot._active_long_running_tasks)), inline=False)
        embed.add_field(name="Storage", value=(await get_storage_status(config))[:1024], inline=False)
        features = "\n".join(f"• {name}: {feature_status_label(enabled)}" for name, enabled in sorted(toggles.items()))
        embed.add_field(name="Feature toggles", value=features[:1024], inline=False)
        embed.set_footer(text="Local checks only; nothing outside was asked.")
        return embed

    def _vision_detail(self) -> str:
        orchestrator = getattr(self.bot, "vision_orchestrator", None)
        if orchestrator is None:
            return "picture making is not running"
        return f"providers: {', '.join(orchestrator.gateway.adapter.providers) or 'none'}"

    async def _memory_detail(self) -> str:
        service = await get_memory_service(self.bot)
        return f"{await service.store.count_active()} memories" if service.enabled else "off (`PERSISTENT_MEMORY_ENABLE`)"

    def _tts_detail(self) -> str:
        manager = getattr(self.bot, "tts_manager", None)
        if manager is None:
            return "not running"
        status = manager.get_status()
        return f"engine={status['engine']}; available={status['available']}; warmup={status['warmup_status']}"

    def _browser_detail(self) -> str:
        health = get_playwright_health()
        state = {True: "ok", False: "failing", None: "not used yet"}[health["available"]]
        where = "remote browser" if _pw_server_url() else "local browser"
        return f"{where}: {state}" + (f" ({health['consecutive_failures']} failures in a row)" if health["consecutive_failures"] else "")


async def setup(bot) -> None:
    await bot.add_cog(OperatorCommands(bot))
    logger.info("✅ OperatorCommands cog loaded")
