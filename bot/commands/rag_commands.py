"""RAG system management commands for Discord bot."""

import asyncio
import contextlib
import re
from pathlib import Path

import discord
from discord.ext import commands

from bot.core.output import safe_send
from bot.rag.config import validate_rag_environment
from bot.rag.hybrid_search import get_hybrid_search
from bot.server_features import is_server_feature_enabled
from bot.utils.logging import get_logger

logger = get_logger(__name__)


def is_admin_user():
    """Custom check that allows admin users in both guilds and DMs.

    Delegates to bot.core.permissions.is_admin_user for centralized logic.
    """
    from bot.core.permissions import is_admin_user as _check

    async def predicate(ctx):
        logger.info(f"[RAG Admin Check] User {ctx.author.id} ({ctx.author.name}) attempting RAG command")

        allowed = await _check(ctx.author, ctx.bot)

        # DM context: only owners/configured admins
        if isinstance(ctx.channel, discord.DMChannel) and not allowed:
            logger.warning(f"[RAG Admin Check] User {ctx.author.id} attempted RAG command in DM")
            return False

        return allowed

    return commands.check(predicate)


# Discord embed limits
DISCORD_EMBED_FIELD_VALUE_LIMIT = 1024


def safe_embed_value(text: str, limit: int = DISCORD_EMBED_FIELD_VALUE_LIMIT) -> str:
    """Safely truncate text to fit within Discord embed limits."""
    if not text:
        return ""

    if len(text) <= limit:
        return text

    # Reserve space for ellipsis
    truncated = text[: limit - 3].rsplit(" ", 1)[0]
    return truncated + "..."


class RAGCommands(commands.Cog):
    """Cog for RAG system management commands."""

    def __init__(self, bot) -> None:
        """Initialize the RAG cog.

        Args:
            bot: The bot instance

        """
        self.bot = bot
        self.hybrid_search = None
        self._init_task = None
        self.admin_ids = bot.admin_ids if hasattr(bot, "admin_ids") else []

        # Initialize hybrid search on startup
        self._init_task = asyncio.create_task(self._init_hybrid_search(), name="rag-init-hybrid-search")
        if self._init_task is not None:
            self._init_task.add_done_callback(lambda t: logger.error(f"hybrid search init failed: {t.exception()}", exc_info=t.exception()) if not t.cancelled() and t.exception() else None)

    async def _init_hybrid_search(self) -> None:
        """Initialize hybrid search."""
        try:
            self.hybrid_search = await get_hybrid_search()
            logger.info("[RAGCog] Hybrid search initialized")
        except Exception as e:
            logger.exception(f"[RAGCog] Failed to initialize hybrid search: {e}")

    async def cog_unload(self) -> None:
        """Cleanup on cog unload."""
        if self._init_task and not self._init_task.done():
            self._init_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._init_task
        if self.hybrid_search:
            await self.hybrid_search.close()

    async def _engine(self, ctx):
        """The search object, or None after telling the user that the knowledge base is off."""
        if not self.hybrid_search:
            self.hybrid_search = await get_hybrid_search()
        if await self.hybrid_search.initialize():
            return self.hybrid_search
        await safe_send(ctx, "❌ The knowledge base is off or did not start. Check `ENABLE_RAG` and the log.")
        return None

    @commands.group(name="rag", invoke_without_command=True)
    @is_admin_user()
    async def rag_group(self, ctx) -> None:
        """RAG system management commands."""
        embed = discord.Embed(
            title="🗂️  RAG System Management",
            description=(
                "`!rag status` - what the knowledge base holds and whether it works\n"
                "`!rag search <query>` - try a search\n"
                "`!rag scan` - read new and changed files (`--force` reads all of them again)\n"
                "`!rag wipe` - ⚠️ delete everything in it"
            ),
            color=discord.Color.blue(),
        )
        await safe_send(ctx, embed=embed)

    @rag_group.command(name="status")
    @is_admin_user()
    async def rag_status(self, ctx) -> None:
        """Show what the knowledge base holds and whether its settings are valid."""
        try:
            engine = self.hybrid_search or await get_hybrid_search()
            collection = (await engine.get_stats()).get("collection_stats", {})
            valid, problems = await asyncio.to_thread(validate_rag_environment)

            embed = discord.Embed(title="🗂️  RAG System Status", color=discord.Color.blue())
            embed.add_field(name="Enabled", value="yes" if engine.enable_rag else "no (`ENABLE_RAG`)")
            embed.add_field(name="Index", value=engine.get_index_state())
            embed.add_field(name="Chunks", value=collection.get("total_chunks", "-"))
            embed.add_field(name="Folder", value=engine.kb_path)
            embed.add_field(name="Embeddings", value=collection.get("embedding_model", "-"))
            embed.add_field(name="Settings", value="✅ valid" if valid else safe_embed_value("❌ " + "\n".join(problems)), inline=False)
            await safe_send(ctx, embed=embed)

        except Exception as e:
            logger.exception(f"[RAG Commands] Status command failed: {e}")
            await safe_send(ctx, f"❌ **Error:** {safe_embed_value(str(e))}")

    @rag_group.command(name="search")
    @is_admin_user()
    async def rag_search(self, ctx, *, query: str) -> None:
        """Search the knowledge base."""
        try:
            if (engine := await self._engine(ctx)) is None:
                return
            results = await engine.search(query, max_results=10)

            embed = discord.Embed(
                title=f"🔍 Results for '{safe_embed_value(query, 100)}'",
                description=None if results else "No results found.",
                color=discord.Color.blue(),
            )
            for i, result in enumerate(results, 1):
                embed.add_field(
                    name=f"{i}. {safe_embed_value(result.title, 200)} ({result.score:.2f})",
                    value=safe_embed_value(result.snippet, 500) or "-",
                    inline=False,
                )
            await safe_send(ctx, embed=embed)

        except Exception as e:
            logger.exception(f"[RAG Commands] Search command failed: {e}")
            await safe_send(ctx, f"❌ **Error:** {safe_embed_value(str(e))}")

    @rag_group.command(name="scan", aliases=["bootstrap"])
    @commands.max_concurrency(1)
    @is_admin_user()
    async def rag_scan(self, ctx, option: str = "") -> None:
        """Read new and changed files from the knowledge base folder; `--force` reads all of them again."""
        try:
            if (engine := await self._engine(ctx)) is None:
                return
            await safe_send(ctx, "📚 Reading the knowledge base folder. Big files take a while...")
            result = await engine.bootstrap.bootstrap_knowledge_base(force_refresh=option == "--force")

            lines = [f"Read {result['files_processed']} files ({result.get('total_chunks', 0)} chunks), {result.get('files_skipped', 0)} unchanged."]
            lines += [f"⚠️ {result[key]}" for key in ("error", "warning") if key in result]
            lines += [f"⚠️ {error}" for error in result.get("errors", [])]
            await safe_send(ctx, "\n".join(lines))

        except Exception as e:
            logger.exception(f"[RAG Commands] Scan command failed: {e}")
            await safe_send(ctx, f"❌ **Error:** {safe_embed_value(str(e))}")

    @rag_group.command(name="wipe")
    @is_admin_user()
    async def rag_wipe(self, ctx) -> None:
        """Wipe the entire RAG database. ⚠️ This action is irreversible!"""
        try:
            # Check bot permissions first
            if ctx.guild:
                bot_member = ctx.guild.get_member(self.bot.user.id)
                if not bot_member:
                    await ctx.send("❌ **Error**: Bot member not found in guild.")
                    return

                required_perms = [
                    "send_messages",
                    "embed_links",
                    "add_reactions",
                    "read_message_history",
                    "use_external_emojis",
                ]

                missing_perms = []
                bot_perms = ctx.channel.permissions_for(bot_member)

                for perm in required_perms:
                    if not getattr(bot_perms, perm, False):
                        missing_perms.append(perm.replace("_", " ").title())

                if missing_perms:
                    perm_list = ", ".join(missing_perms)
                    error_msg = f"❌ **Missing Permissions**: The bot needs the following permissions: {perm_list}"
                    try:
                        await ctx.send(error_msg)
                    except discord.Forbidden:
                        logger.exception("[RAG Commands] Cannot send permission error message - missing Send Messages permission")
                    return

            # Verify hybrid search is initialized
            if not self.hybrid_search:
                self.hybrid_search = await get_hybrid_search()

            # Wipe the collection
            success = await self.hybrid_search.wipe_collection()

            if success:
                embed = discord.Embed(
                    title="🗑️ Database Wiped",
                    description="The RAG database has been successfully wiped.",
                    color=discord.Color.green(),
                )
            else:
                embed = discord.Embed(
                    title="❌ Wipe Failed",
                    description="Failed to wipe the RAG database.",
                    color=discord.Color.red(),
                )

            await ctx.send(embed=embed)

        except Exception as e:
            logger.exception(f"[RAG Commands] Wipe command failed: {e}")
            await ctx.send(f"❌ **Error:** {safe_embed_value(str(e))}")

    @commands.command(name="index")
    @commands.cooldown(2, 120, type=commands.BucketType.user)
    async def index_message_content(self, ctx, *, text: str | None = None) -> None:
        """Index the current message text, URLs, and supported attachments into RAG."""
        try:
            hybrid_search = self.hybrid_search or getattr(ctx.bot, "hybrid_search", None)
            if hybrid_search is None:
                hybrid_search = await get_hybrid_search()
            if hybrid_search is None:
                await ctx.send("❌ RAG indexing is unavailable right now.")
                return

            guild_id = getattr(getattr(ctx, "guild", None), "id", None)
            if guild_id is not None and not is_server_feature_enabled(guild_id, "rag"):
                await ctx.send("❌ RAG is disabled on this server.")
                return

            message = getattr(ctx, "message", None)
            attachments = list(getattr(message, "attachments", []) or [])
            raw_text = (text or "").strip()
            urls = re.findall(r"https?://\S+", raw_text)
            text_without_urls = re.sub(r"https?://\S+", " ", raw_text).strip()

            work_items = []
            if text_without_urls:
                work_items.append(("text", text_without_urls, None))
            for url in urls:
                work_items.append(("url", url, None))
            for attachment in attachments:
                work_items.append(("attachment", attachment, None))

            if not work_items:
                await ctx.send("Usage: `!index <text>` or attach files / paste a URL to index.")
                return

            guild_id = getattr(getattr(ctx, "guild", None), "id", None)
            user_id = getattr(getattr(ctx, "author", None), "id", None)
            message_id = getattr(message, "id", None)
            base_metadata = {
                "guild_id": guild_id,
                "channel_id": getattr(getattr(ctx, "channel", None), "id", None),
                "user_id": user_id,
                "message_id": message_id,
                "source": "discord",
            }

            queue_enabled = bool(getattr(getattr(hybrid_search, "_indexing_queue", None), "enabled", False))
            action_verb = "Queued" if queue_enabled else "Indexed"
            successes = 0
            failures = []

            for kind, item, _ in work_items:
                if kind == "text":
                    source_id = f"discord://guild/{guild_id}/message/{message_id}/text"
                    ok = await hybrid_search.add_document(
                        source_id=source_id,
                        text=item,
                        metadata={**base_metadata, "source_type": "text"},
                        file_type="text",
                    )
                    if ok:
                        successes += 1
                    else:
                        failures.append("text content")
                    continue

                if kind == "url":
                    try:
                        from bot.document_ingest import ingest_document_from_url

                        extracted = await ingest_document_from_url(item)
                        extracted_text = (extracted or {}).get("text") or ""
                        if not extracted_text:
                            failures.append(item)
                            continue
                        source_id = f"discord://guild/{guild_id}/message/{message_id}/url/{len(failures) + successes}"
                        ok = await hybrid_search.add_document(
                            source_id=source_id,
                            text=extracted_text,
                            metadata={
                                **base_metadata,
                                "source_type": "url",
                                "url": item,
                                "extraction_metadata": (extracted or {}).get("metadata", {}),
                            },
                            file_type="url",
                        )
                        if ok:
                            successes += 1
                        else:
                            failures.append(item)
                    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
                        failures.append(f"{item} ({exc})")
                    continue

                try:
                    from bot.document_ingest import ingest_document_attachment

                    extracted = await ingest_document_attachment(item)
                    extracted_text = (extracted or {}).get("text") or ""
                    if not extracted_text:
                        failures.append(getattr(item, "filename", "attachment"))
                        continue
                    source_id = f"discord://guild/{guild_id}/message/{message_id}/attachment/{getattr(item, 'filename', 'attachment')}"
                    ok = await hybrid_search.add_document(
                        source_id=source_id,
                        text=extracted_text,
                        metadata={
                            **base_metadata,
                            "source_type": "attachment",
                            "filename": getattr(item, "filename", "attachment"),
                            "attachment_metadata": (extracted or {}).get("metadata", {}),
                        },
                        file_type=Path(getattr(item, "filename", "attachment")).suffix.lstrip(".") or "attachment",
                    )
                    if ok:
                        successes += 1
                    else:
                        failures.append(getattr(item, "filename", "attachment"))
                except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
                    failures.append(f"{getattr(item, 'filename', 'attachment')} ({exc})")

            if successes == 0 and failures:
                await ctx.send(f"❌ RAG indexing failed for: {safe_embed_value(', '.join(failures), 1800)}")
                return

            summary = f"{action_verb} {successes} item{'s' if successes != 1 else ''}."
            if failures:
                summary += f" Failed: {safe_embed_value(', '.join(failures), 1200)}"
            await ctx.send(summary)
        except Exception as e:
            logger.exception(f"[RAG Commands] Index-this command failed: {e}")
            await ctx.send(f"❌ **Error:** {safe_embed_value(str(e))}")


async def setup(bot) -> None:
    """Add the RAG cog to the bot."""
    await bot.add_cog(RAGCommands(bot))
