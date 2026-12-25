"""The real bot, with only Discord, the model and the network faked. [CA]

Its commands were tested with a fake context or a fake router. So nothing noticed that the model answered
`@bot !remindme`, that `!ss` gave the router arguments it does not take, or that a feature switched off
stayed on until a restart. Here a test types a message and reads what gets sent.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import discord
from openai.resources.chat.completions import AsyncCompletions
from openai.types.chat import ChatCompletion

ADMIN, OTHER_ADMIN, MEMBER, BOT, SERVER, CHANNEL, DM, ADMIN_ROLE = range(111000000000000001, 111000000000000009)
AT_BOT = f"<@{BOT}>"
MODEL_ANSWER = "model answer"
WAIT_S = 20

_count = itertools.count()


def _user(uid: int) -> dict:
    return {"id": str(uid), "username": f"user{uid % 100}", "discriminator": "0", "avatar": None, "global_name": None, "bot": uid == BOT}


def _message(uid: int, text: str, channel: int, **extra) -> dict:
    data = {
        "id": str(discord.utils.time_snowflake(discord.utils.utcnow()) + next(_count) % 4000),
        "channel_id": str(channel),
        "author": _user(uid),
        "content": text,
        "timestamp": discord.utils.utcnow().isoformat(),
        "mentions": [_user(BOT)] if AT_BOT in text else [],
        **dict.fromkeys(("tts", "mention_everyone", "pinned"), False),
        **dict.fromkeys(("type", "flags"), 0),
        **{key: [] for key in ("mention_roles", "attachments", "embeds", "components")},
        "edited_timestamp": None,
    }
    if channel == CHANNEL:
        roles = [str(ADMIN_ROLE)] if uid in (ADMIN, OTHER_ADMIN) else []
        data |= {"guild_id": str(SERVER), "member": {"roles": roles, "joined_at": None, "deaf": False, "mute": False, "flags": 0}}
    return data | extra


def _server() -> dict:
    def role(rid: int, permissions: discord.Permissions) -> dict:
        return {"id": str(rid), "name": str(rid), "permissions": str(permissions.value), "position": 0, "color": 0, "hoist": False, "managed": False, "mentionable": False}

    channel = {"id": str(CHANNEL), "type": 0, "name": "general", "position": 0, "permission_overwrites": []}
    member = {"user": _user(BOT), "roles": [str(ADMIN_ROLE)], "joined_at": None, "deaf": False, "mute": False, "flags": 0}
    roles = [role(SERVER, discord.Permissions.text()), role(ADMIN_ROLE, discord.Permissions(administrator=True))]
    return {"id": str(SERVER), "name": "test", "owner_id": "1", "member_count": 3, "roles": roles, "channels": [channel], "members": [member]}


def _refuse_what_discord_refuses(body: dict, files) -> None:
    fields = [field for embed in body.get("embeds") or [] for field in embed.get("fields") or []]
    fits = len(body.get("content") or "") <= 2000 and all(0 < len(field["value"]) <= 1024 for field in fields)
    if not fits or not (body.get("content") or body.get("embeds") or files):
        raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "Invalid Form Body")


def _words(body: dict) -> str:
    """All that people can read in a message."""
    parts = [body.get("content")]
    for embed in body.get("embeds") or []:
        parts += [embed.get("title"), embed.get("description")]
        parts += [part for field in embed.get("fields") or [] for part in (field["name"], field["value"])]
    return "\n".join(filter(None, parts))


class _Errors(logging.Handler):
    def __init__(self, into: list[str]) -> None:
        super().__init__(logging.ERROR)
        self.into = into

    def emit(self, record: logging.LogRecord) -> None:
        self.into.append(record.getMessage())


class LiveBot:
    """Type to the bot with ``type``; ``sent``, ``asked`` and ``errors`` are about the last thing typed."""

    def __init__(self, bot) -> None:
        self.bot = bot
        self.sent: list[str] = []
        self.asked: list[list[dict]] = []  # what the model was given
        self.errors: list[str] = []
        self.history: list[dict] = []  # what Discord has in its channels, newest first

    async def type(self, text: str, *, by: int = ADMIN, where: int = CHANNEL, then: str | None = None, **extra) -> str:
        """Send ``text`` to the bot, and ``then`` once it asks something back. Returns all it sent."""
        for seen in (self.sent, self.asked, self.errors):
            seen.clear()
        for command in self.bot.walk_commands():
            command._buckets._cache.clear()  # cooldowns
        self._deliver(text, by, where, **extra)
        async with asyncio.timeout(WAIT_S):
            if then:
                while not self.sent:
                    await asyncio.sleep(0.01)
                self._deliver(then, by, where)
            await self._settled(by)
        return "\n".join(self.sent)

    def _deliver(self, text: str, by: int, where: int, **extra) -> None:
        self.bot._connection.parse_message_create(_message(by, text, where, **extra))

    async def _settled(self, by: int) -> None:
        """Wait until the bot is done with the messages. A command that failed gets its answer from an event of its own."""
        await self._events_done()
        if queue := self.bot.message_processor._user_queues.get(str(by)):
            await queue.join()
        await asyncio.gather(*self.bot._active_long_running_tasks.values())
        await self._events_done()

    @staticmethod
    async def _events_done() -> None:
        while events := {task for task in asyncio.all_tasks() if task.get_name().startswith("discord.py: on_")}:
            await asyncio.wait(events)

    async def request(self, route, *, files=None, form=None, **kwargs) -> dict | list:
        """Discord's side of the REST calls."""
        body = kwargs.get("json") or next((json.loads(part["value"]) for part in form or () if part["name"] == "payload_json"), {})
        if route.method in ("POST", "PATCH") and "/messages" in route.path:
            _refuse_what_discord_refuses(body, files)
            self.sent.append(_words(body))
            return _message(BOT, body.get("content") or "", int(route.channel_id), embeds=body.get("embeds") or [])
        if route.method == "GET" and "/messages/" in route.path:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
        if route.path == "/users/@me/channels":
            return {"id": str(DM), "type": 1, "recipients": [_user(int(body["recipient_id"]))]}
        if route.path.endswith("/messages"):
            after = int((kwargs.get("params") or {}).get("after", 0))
            return [message for message in self.history if message["channel_id"] == str(route.channel_id) and int(message["id"]) > after]
        return {}

    async def answer(self, _completions, *, messages=(), model="", **_kwargs) -> ChatCompletion:
        """The model's side."""
        self.asked.append(list(messages))
        choice = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": MODEL_ANSWER}}
        return ChatCompletion.model_validate({"id": "x", "object": "chat.completion", "created": 1, "model": model, "choices": [choice]})


def _settings(folder) -> dict[str, str]:
    (folder / "persona.txt").write_text("You are a bot.")
    off = dict.fromkeys(("DASHBOARD_ENABLED", "RSS_FEEDS_ENABLED", "ENABLE_RAG", "PROMETHEUS_ENABLED", "STREAMING_ENABLE"), "false")
    return off | {
        "DISCORD_TOKEN": "x" * 60,
        "OPENAI_API_KEY": "none",
        "OPENAI_TEXT_MODEL": "test-model",
        "TOOLS_ENABLED": "true",
        "OWNER_IDS": str(ADMIN),
        "PROMPT_FILE": str(folder / "persona.txt"),
        "VL_PROMPT_FILE": str(folder / "persona.txt"),
        "SERVER_PROFILE_DIR": str(folder / "server_profiles"),
        "ENHANCED_CONTEXT_FILE_PATH": str(folder / "context.json"),
        "SERVER_ARCHIVE_ENABLE": "true",
        "SERVER_ARCHIVE_DB_PATH": str(folder / "archive.sqlite3"),
        "PERSISTENT_MEMORY_SQLITE_PATH": str(folder / "memory.db"),
    }


def _forget_the_last_bot(monkeypatch) -> None:
    """What the bot has once per process, so that it would come from the test before."""
    from bot.config import invalidate_config_cache
    from bot.janitor import Janitor
    from bot.memory.profiles import server_cache, user_cache

    invalidate_config_cache()
    server_cache.clear()
    user_cache.clear()
    for service in ("memory.service._memory_service", "memory.archive_distiller._service", "server_archive.service._service"):
        monkeypatch.setattr(f"bot.{service}", None)
    monkeypatch.setattr("bot.tts.state.tts_state.one_time_tts", set())
    monkeypatch.setattr("bot.config_reload._last_reload_call_time", 0)
    monkeypatch.setattr("bot.janitor._janitor", Janitor())


@asynccontextmanager
async def running(monkeypatch, folder):
    """A bot that is logged in and in one server."""
    from bot.config import load_config
    from bot.core.bot import LLMBot
    from bot.core.startup import create_bot_intents, get_prefix

    def no_network(*_args, **_kwargs):
        raise OSError("no network in tests")

    monkeypatch.chdir(folder)
    monkeypatch.setattr("socket.getaddrinfo", no_network)
    for name, value in _settings(folder).items():
        monkeypatch.setenv(name, value)
    _forget_the_last_bot(monkeypatch)

    bot = LLMBot(config=load_config(), command_prefix=get_prefix, intents=create_bot_intents(), help_command=None)
    live, state = LiveBot(bot), bot._connection
    monkeypatch.setattr(AsyncCompletions, "create", lambda *args, **kwargs: live.answer(*args, **kwargs))
    await bot._async_setup_hook()
    bot.http.request = live.request
    state.user = state._users[BOT] = discord.ClientUser(state=state, data=_user(BOT))
    await bot.setup_hook()
    state._add_guild_from_data(_server())
    bot._ready.set()
    bot._is_ready.set()

    watch = _Errors(live.errors)
    logging.getLogger().addHandler(watch)
    try:
        yield live
    finally:
        logging.getLogger().removeHandler(watch)
        rest = asyncio.all_tasks() - {asyncio.current_task()}
        for task in rest:
            task.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        _forget_the_last_bot(monkeypatch)
