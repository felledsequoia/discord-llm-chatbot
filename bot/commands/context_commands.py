"""Commands about the chat history: see it, clear it, or stay out of it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from discord.ext import commands

from bot.core.output import safe_reply

if TYPE_CHECKING:
    from bot.memory.enhanced_context_manager import EnhancedContextManager

HELP = """🧠 **Chat history**
I store the last {window} messages of each chat, so I can follow the conversation.
• `!context_stats`: what I have stored of this chat
• `!context_reset`: forget this chat
• `!privacy_optout`: delete your messages and stop storing new ones
• `!privacy_optin`: store them again

**Where it is kept**
• Server chats: on disk, encrypted. DMs: in memory only, gone when I restart.
• Long-term memories are separate: see `!memories-show` and `!memory-disable`.
• Admins can keep copies of their own: the server archive, and the dashboard, which includes DMs."""


class ContextCommands(commands.Cog):
    """What the bot has stored of a chat, and how to make it forget."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @property
    def _history(self) -> EnhancedContextManager:
        return self.bot.enhanced_context_manager

    @commands.command(name="context_reset", aliases=["reset_context", "clear_context"])
    async def context_reset(self, ctx: commands.Context) -> None:
        """Forget the stored messages of this channel, thread or DM."""
        await self._history.reset_context(ctx.message)
        await safe_reply(ctx.message, "🧹 Done, I forgot this chat. I can still read what is on Discord itself, for example when you reply to an older message.")

    @commands.command(name="context_stats", aliases=["ctx_stats"])
    async def context_stats(self, ctx: commands.Context) -> None:
        """Show what is stored of this chat."""
        stored, theirs = self._history.count_stored(ctx.message)
        choice = "stored (`!privacy_optout` stops that)"
        if self._history.is_privacy_opted_out(ctx.message.author.id):
            choice = "not stored, you opted out (`!privacy_optin` undoes that)"
        await safe_reply(
            ctx.message,
            f"📊 **This chat**\n• Stored: {stored} of at most {self._history.history_window} messages, {theirs} of them yours\n"
            f"• I use a message for {self._history.max_age.total_seconds() / 60:.0f} minutes\n• Your messages are {choice}",
        )

    @commands.command(name="privacy_optout", aliases=["opt_out", "no_context"])
    async def privacy_optout(self, ctx: commands.Context) -> None:
        """Delete your messages from the chat history and stop storing new ones."""
        saved = await self._history.set_privacy_opt_out(ctx.message.author.id)
        await safe_reply(
            ctx.message,
            "🔒 Done. I deleted your messages, and my answers to them, from my chat history, and I won't store new ones. So I may not know what you said a moment ago.\n"
            "This does not cover what is on Discord itself (I can still read the chat there), long-term memories (`!memory-disable`) or copies that admins keep "
            "(server archive, dashboard). `!privacy_optin` undoes it." + ("" if saved else "\n⚠️ I could not save your choice, so it only lasts until I restart."),
        )

    @commands.command(name="privacy_optin", aliases=["opt_in", "enable_context"])
    async def privacy_optin(self, ctx: commands.Context) -> None:
        """Have your messages stored in the chat history again."""
        await self._history.set_privacy_opt_out(ctx.message.author.id, opt_out=False)
        await safe_reply(ctx.message, "✔ Done, I store your messages in my chat history again.")

    @commands.command(name="context_help", aliases=["ctx_help"])
    async def context_help(self, ctx: commands.Context) -> None:
        """Explain the chat history and its commands."""
        await safe_reply(ctx.message, HELP.format(window=self._history.history_window))


async def setup(bot: commands.Bot) -> None:
    """Set up context commands."""
    await bot.add_cog(ContextCommands(bot))
