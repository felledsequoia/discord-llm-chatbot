"""Memory-related commands for the Discord bot.

This module provides commands to manage user and server memories.
"""

import asyncio
import logging

import discord
from discord.ext import commands

# Import bot modules
from bot.command_parser import usage
from bot.core.confirm import confirmed
from bot.core.output import safe_send
from bot.memory import add_explicit_memory, delete_memory, get_memory_distiller, get_server_profile, list_user_memories, save_server_profile, search_user_memories, server_memories, wipe_user_memories
from bot.memory.curator import is_safe_memory_text
from bot.memory.scoring import has_words
from bot.memory.service import SEARCH_READ_LIMIT, CuratedMemoryService

logger = logging.getLogger(__name__)

MAX_MEMORY_CHARS = 2000
# The part of a memory's id that people see, and type back.
SHOWN_ID_CHARS = 8
MAX_LISTED = 25  # the most fields one Discord embed can have
SHOWN_CHARS = 900  # of one memory in a list: a field holds 1024


class MemoryCommands(commands.Cog):
    """Commands for managing user and server memories."""

    def __init__(self, bot) -> None:
        self.bot = bot
        self._distill_once_tasks: dict[str, asyncio.Task] = {}

    async def _add_curated_memory(
        self,
        ctx,
        *,
        content: str,
        context_type: str = "user_preference",
    ) -> None:
        content = (content or "").strip()
        try:
            refusal = await self._why_not_saved(str(ctx.author.id), content)
            if refusal:
                await ctx.send(refusal)
                return
            record = await add_explicit_memory(
                user_id=str(ctx.author.id),
                text=content,
                guild_id=str(ctx.guild.id) if getattr(ctx, "guild", None) else None,
                channel_id=str(ctx.channel.id) if getattr(ctx, "channel", None) else None,
                thread_id=str(ctx.channel.id) if isinstance(ctx.channel, discord.Thread) else None,
                source_message_id=str(getattr(ctx.message, "id", None)) if getattr(ctx, "message", None) else None,
                context_type=context_type,
                source="explicit_memory_command",
                metadata={"command": ctx.command.qualified_name if getattr(ctx, "command", None) else "memory-add"},
            )
        except Exception as exc:
            logger.error("Failed to persist curated memory: %s", exc, exc_info=True)
            await ctx.send("❌ Failed to save memory. Please try again.")
            return

        await ctx.send(f"✅ Memory saved. ID: `{record.memory_id[:SHOWN_ID_CHARS]}`")

    @staticmethod
    def _bad_text(content: str) -> str | None:
        """Why this text can't become a memory, of a person or of a server; None when it can."""
        if not content:
            return "❌ Memory content cannot be empty."
        if len(content) > MAX_MEMORY_CHARS:
            return f"❌ Memory too long. Maximum length is {MAX_MEMORY_CHARS} characters."
        if not is_safe_memory_text(content):
            return "❌ That looks like a secret or internal/system text, not a memory. Not saved."
        return None

    @classmethod
    async def _why_not_saved(cls, user_id: str, content: str) -> str | None:
        """What to tell the user when this can't become a memory; None when it can."""
        if refusal := cls._bad_text(content):
            return refusal
        if not CuratedMemoryService.user_allows_memory(user_id):
            return "❌ Memory is off for you, so I saved nothing. `!memory-enable` turns it back on."
        words = content.casefold().split()
        if any(record.text.casefold().split() == words for record in await list_user_memories(user_id, limit=SEARCH_READ_LIMIT)):
            return "❌ You already have that memory saved."
        return None

    async def _show_curated_memories(self, ctx, limit: int = 5) -> None:
        limit = min(max(1, int(limit)), 20)
        records = await list_user_memories(str(ctx.author.id), limit=limit)
        if not records:
            await ctx.send("You don't have any durable memories yet. Use `!memory-add <content>` to add one!")
            return

        embed = discord.Embed(
            title=f"Your Durable Memories ({len(records)})",
            color=discord.Color.blurple(),
        )
        for idx, record in enumerate(records, 1):
            embed.add_field(
                name=f"{idx}. {record.memory_id[:SHOWN_ID_CHARS]} · {record.context_type}",
                value=(record.summary or record.text)[:1024],
                inline=False,
            )
        await safe_send(ctx, embed=embed)

    async def _delete_curated_memory(self, ctx, query: str) -> None:
        """Delete the one memory that an id, or words from it, point to. Never guess between several. [SFT]"""
        query = (query or "").strip(" `")
        if not query:
            await ctx.send("❌ Usage: `!memory-del <id, or words from it>`")
            return

        user_id = str(ctx.author.id)
        records = await list_user_memories(user_id, limit=SEARCH_READ_LIMIT)
        by_id = [r for r in records if len(query) >= SHOWN_ID_CHARS and r.memory_id.startswith(query.lower())]
        matches = by_id or [r for r in records if has_words(r.summary, query)]
        shown = [f"`{r.memory_id[:SHOWN_ID_CHARS]}` {r.summary[:200]}" for r in matches[:10]]
        if not matches:
            await ctx.send("❌ None of your memories has that id or those words. `!memory-show` lists them.")
        elif len(matches) > 1:
            await safe_send(ctx, "\n".join([f"🔎 {len(matches)} of your memories have those words. Delete one by its id:", *shown]))
        elif await delete_memory(matches[0].memory_id, owner_id=user_id):
            await safe_send(ctx, f"✅ Deleted memory {shown[0]}")
        else:
            await ctx.send("❌ Failed to delete memory. Please try again.")

    async def _wipe_curated_memories(self, ctx) -> None:
        try:
            count = await wipe_user_memories(str(ctx.author.id))
            await ctx.send(f"✅ Wiped {count} durable memories.")
        except Exception as exc:
            logger.error("Failed to wipe curated memories: %s", exc, exc_info=True)
            await ctx.send("❌ Failed to wipe memories. Please try again.")

    async def _search_curated_memories(self, ctx, query: str, limit: int = 5) -> None:
        query = (query or "").strip()
        if not query:
            await ctx.send("❌ Usage: `!memory-search <query>`")
            return

        records = await search_user_memories(str(ctx.author.id), query, limit=min(max(1, limit), 10))
        if not records:
            await ctx.send("No matching durable memories found.")
            return

        embed = discord.Embed(title=f"Memory Search: {query}", color=discord.Color.gold())
        for idx, record in enumerate(records, 1):
            embed.add_field(
                name=f"{idx}. {record.memory_id[:SHOWN_ID_CHARS]} · {record.context_type}",
                value=(record.summary or record.text)[:1024],
                inline=False,
            )
        await safe_send(ctx, embed=embed)

    @commands.command(name="memory-add")
    async def memory_add_direct(self, ctx, *, content: str) -> None:
        await self._add_curated_memory(ctx, content=content, context_type="user_preference")

    @commands.command(name="memory-show")
    async def memory_show_direct(self, ctx, limit: int = 5) -> None:
        await self._show_curated_memories(ctx, limit=limit)

    @commands.command(name="memory-del")
    async def memory_del_direct(self, ctx, *, query: str) -> None:
        await self._delete_curated_memory(ctx, query=query)

    @commands.command(name="memory-wipe")
    @commands.cooldown(1, 120, commands.BucketType.user)
    async def memory_wipe_direct(self, ctx) -> None:
        await self._wipe_curated_memories(ctx)

    @commands.command(name="memory-search")
    async def memory_search_direct(self, ctx, *, query: str) -> None:
        await self._search_curated_memories(ctx, query=query)

    @commands.command(name="memory-distill-status", aliases=["memory-distil-status"])
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def memory_distill_status(self, ctx) -> None:
        distiller = await get_memory_distiller(self.bot)
        status = await distiller.get_status(guild_id=str(ctx.guild.id))
        running_task = self._distill_once_tasks.get(str(ctx.guild.id))
        running = bool(running_task and not running_task.done())
        last_run = status.get("last_run") or {}
        scanned_count = int(last_run.get("scanned_count", 0) or 0)
        candidate_count = int(last_run.get("candidate_count", 0) or 0)
        rejected_count = int(last_run.get("rejected_count", 0) or 0)
        accepted_count = int(last_run.get("accepted_count", 0) or 0)
        merged_count = int(last_run.get("merged_count", 0) or 0)
        skipped_early_count = max(0, scanned_count - candidate_count)
        candidate_rejected_count = max(0, rejected_count - skipped_early_count)
        embed = discord.Embed(
            title="Memory Distiller Status",
            color=discord.Color.blue() if status.get("enabled") else discord.Color.dark_grey(),
        )
        embed.add_field(name="Enabled", value=str(status.get("enabled")), inline=True)
        embed.add_field(name="Dry run", value=str(status.get("dry_run")), inline=True)
        embed.add_field(name="Started", value=str(status.get("started")), inline=True)
        embed.add_field(name="Running", value=str(running), inline=True)
        embed.add_field(name="Backlog", value=str(status.get("backlog")), inline=True)
        embed.add_field(name="Batch size", value=str(status.get("batch_size")), inline=True)
        embed.add_field(name="Interval", value=f"{status.get('interval_seconds')}s", inline=True)
        embed.add_field(name="Scanned", value=str(scanned_count), inline=True)
        embed.add_field(name="Skipped early", value=str(skipped_early_count), inline=True)
        embed.add_field(name="Candidate rejected", value=str(candidate_rejected_count), inline=True)
        embed.add_field(name="Accepted", value=str(accepted_count), inline=True)
        embed.add_field(name="Merged", value=str(merged_count), inline=True)
        if status.get("skipped_reason"):
            embed.add_field(name="Not running because", value=str(status["skipped_reason"]), inline=False)
        if last_run:
            embed.add_field(
                name="Last run",
                value=(f"candidate_count={candidate_count} total_rejected={rejected_count}"),
                inline=False,
            )
        await ctx.send(embed=embed)

    @commands.command(name="memory-distill-once", aliases=["memory-distil-once"])
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def memory_distill_once(self, ctx) -> None:
        guild_id = str(ctx.guild.id)
        existing = self._distill_once_tasks.get(guild_id)
        if existing and not existing.done():
            await ctx.send("⏳ Memory distillation is already running for this server.")
            return
        if existing and existing.done():
            self._distill_once_tasks.pop(guild_id, None)

        distiller = await get_memory_distiller(self.bot)
        start_embed = discord.Embed(
            title="Memory Distillation Started",
            description="Running `!memory-distill-once` in the background.",
            color=discord.Color.gold(),
        )
        start_embed.add_field(name="Mode", value="background", inline=True)
        start_embed.add_field(name="Status", value="running", inline=True)
        await ctx.send(embed=start_embed)

        async def _run_and_report() -> None:
            try:
                result = await distiller.run_once()
                done_embed = discord.Embed(
                    title="Memory Distillation Complete",
                    color=discord.Color.green(),
                )
                done_embed.add_field(
                    name="Scanned",
                    value=str(result.get("scanned_count", 0)),
                    inline=True,
                )
                done_embed.add_field(
                    name="Candidates",
                    value=str(result.get("candidate_count", 0)),
                    inline=True,
                )
                done_embed.add_field(
                    name="Accepted",
                    value=str(result.get("accepted_count", 0)),
                    inline=True,
                )
                done_embed.add_field(
                    name="Rejected",
                    value=str(result.get("rejected_count", 0)),
                    inline=True,
                )
                done_embed.add_field(name="Merged", value=str(result.get("merged_count", 0)), inline=True)
                done_embed.add_field(name="Dry run", value=str(result.get("dry_run", True)), inline=True)
                if result.get("skipped_reason"):
                    done_embed.add_field(name="Skipped because", value=str(result["skipped_reason"]), inline=False)
                await ctx.send(embed=done_embed)
            except Exception as exc:
                logger.exception("Background memory distillation failed")
                await safe_send(ctx, f"❌ Memory distillation failed: `{exc}`")
            finally:
                task = self._distill_once_tasks.get(guild_id)
                if task is not None and task.done():
                    self._distill_once_tasks.pop(guild_id, None)

        task = asyncio.create_task(_run_and_report(), name=f"memory-distill-once-{guild_id}")
        self._distill_once_tasks[guild_id] = task

        def _cleanup(_task: asyncio.Task) -> None:
            current = self._distill_once_tasks.get(guild_id)
            if current is _task:
                self._distill_once_tasks.pop(guild_id, None)

        task.add_done_callback(_cleanup)

    @commands.command(name="memory-distill-dryrun")
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def memory_distill_dryrun(self, ctx, mode: str) -> None:
        mode = (mode or "").strip().lower()
        if mode not in {"on", "off"}:
            await ctx.send("❌ Usage: `!memory-distill-dryrun <on|off>`")
            return
        distiller = await get_memory_distiller(self.bot)
        distiller.set_dry_run(mode == "on")
        await ctx.send(f"✅ Memory distiller dry-run set to `{distiller.dry_run}`.")

    @commands.group(name="memory", invoke_without_command=True)
    async def memory_group(self, ctx) -> None:
        """Save, list or delete what I remember about you."""
        await safe_send(ctx, usage(ctx.command))

    @memory_group.command(name="add")
    @commands.cooldown(1, 10, commands.BucketType.user)  # [BUGFIX] Rate limit added
    async def add_memory_cmd(self, ctx, *, content: str) -> None:
        """Save something about you that I should remember.

        Example:
        !memory add I prefer to be called by my nickname, not my full name

        """
        await self._add_curated_memory(ctx, content=content)

    @memory_group.command(name="list")
    async def list_memories_cmd(self, ctx, limit: int = 5) -> None:
        """List what I remember about you, newest first.

        Args:
            limit: Number of memories to show (default: 5, max: 20)

        Example:
        !memory list 3 - Show your 3 most recent memories

        """
        await self._show_curated_memories(ctx, limit=limit)

    @memory_group.command(name="clear")
    async def clear_memories_cmd(self, ctx) -> None:
        """Delete all I remember about you, after you confirm."""
        if await confirmed(ctx, "Delete ALL your memories?"):
            await self._wipe_curated_memories(ctx)

    @commands.group(
        name="server-memory",
        description="Manage server memories (Admin only)",
        invoke_without_command=True,
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def server_memory_group(self, ctx) -> None:
        """Save, list or delete what I know about this server. For admins."""
        await safe_send(ctx, usage(ctx.command))

    @server_memory_group.command(name="add")
    @commands.has_permissions(administrator=True)
    async def server_memory_add(self, ctx, *, content: str) -> None:
        """Save something about this server that I should know in every answer here."""
        content = content.strip()
        saved = server_memories(ctx.guild.id)
        if refusal := self._bad_text(content):
            await ctx.send(refusal)
            return
        if any(memory["content"].casefold() == content.casefold() for memory in saved):
            await ctx.send("❌ That server memory is already saved.")
            return
        memory = {
            "content": content,
            "timestamp": discord.utils.utcnow().isoformat(),
            "added_by": str(ctx.author),
            "context": f"Added in #{getattr(ctx.channel, 'name', 'unknown')}",
        }
        if not save_server_profile({**get_server_profile(ctx.guild.id), "memories": [*saved, memory]}):
            await ctx.send("❌ Failed to save server memory. Please try again.")
            return
        await ctx.send(f"✅ Server memory added! There are now {len(server_memories(ctx.guild.id))} server memories.")

    @server_memory_group.command(name="list")
    @commands.has_permissions(administrator=True)
    async def server_memory_list(self, ctx) -> None:
        """List what I know about this server, newest first."""
        memories = server_memories(ctx.guild.id)
        if not memories:
            await ctx.send("No server memories found. Use `!server-memory add <content>` to add one!")
            return
        embed = discord.Embed(title=f"Server Memories ({len(memories)} total)", color=discord.Color.green())
        for number, memory in enumerate(reversed(memories[-MAX_LISTED:]), 1):
            origin = f"*Added by {memory.get('added_by', 'unknown')}, {str(memory.get('timestamp', ''))[:10]}*"
            embed.add_field(name=f"Memory #{number}", value=f"{memory['content'][:SHOWN_CHARS]}\n{origin}", inline=False)
        if len(memories) > MAX_LISTED:
            embed.set_footer(text=f"Showing {MAX_LISTED} most recent of {len(memories)} memories.")
        await safe_send(ctx, embed=embed)

    @server_memory_group.command(name="clear")
    @commands.has_permissions(administrator=True)
    async def server_memory_clear(self, ctx) -> None:
        """Delete all I know about this server, after you confirm."""
        if not server_memories(ctx.guild.id):
            await ctx.send("No server memories found to clear.")
            return
        if not await confirmed(ctx, "Delete ALL memories of this server?"):
            return
        count = len(server_memories(ctx.guild.id))
        # Twice: the first save moves the old file, with the memories in it, to the backup copy. [SFT]
        emptied = {**get_server_profile(ctx.guild.id), "memories": []}
        if save_server_profile(emptied) and save_server_profile(emptied):
            await ctx.send(f"✅ Successfully cleared {count} server memories.")
        else:
            await ctx.send("❌ Failed to clear server memories. Please try again.")


async def setup(bot) -> None:
    """Add memory commands to the bot."""
    if not bot.get_cog("MemoryCommands"):
        await bot.add_cog(MemoryCommands(bot))
    else:
        logger.warning("'MemoryCommands' cog already loaded, skipping setup.")
