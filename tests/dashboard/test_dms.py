"""DM pages show both sides of a talk, once each, and dashboard sends ping no one by accident."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.dashboard import server as server_module
from bot.dashboard.audit_store import AuditStore
from bot.dashboard.auth import SessionStore
from bot.dashboard.backfill import BackfillJobStore
from bot.dashboard.config import DashboardConfig
from bot.dashboard.dm_store import DMStore
from bot.dashboard.message_store import MessageStore
from bot.dashboard.routes import setup_routes
from bot.dashboard.server import DashboardServer
from bot.dashboard.services import DashboardServices

if TYPE_CHECKING:
    from pathlib import Path

DM_ID, ANN_ID, ROOM_ID = 900, 100, 700
AUTH = {"Authorization": "Bearer token"}
START = datetime.now(UTC) - timedelta(hours=1)


def _person(uid: int, name: str, *, bot: bool = False) -> SimpleNamespace:
    avatar = SimpleNamespace(url=f"https://cdn.discordapp.com/{uid}.png")
    return SimpleNamespace(id=uid, name=name, global_name=name, display_name=name, bot=bot, display_avatar=avatar, dm_channel=None)


ME, ANN = _person(1, "ronin", bot=True), _person(ANN_ID, "ann")


def _not_found() -> discord.NotFound:
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "unknown")


class _Talk:
    """A channel on Discord: what history() reads and send() adds."""

    def __init__(self, spec: type, channel_id: int, **attrs) -> None:
        self.messages: list[SimpleNamespace] = []
        self.channel = MagicMock(spec=spec, id=channel_id, **attrs)
        self.channel.history = self._history
        self.channel.send = AsyncMock(side_effect=lambda text, **_: self.say(ME, text))
        self.channel.fetch_message = AsyncMock(return_value=SimpleNamespace(to_reference=lambda: "the original"))

    def say(self, author: SimpleNamespace, text: str) -> SimpleNamespace:
        number = len(self.messages) + 1
        message = SimpleNamespace(
            id=5000 + number,
            channel=self.channel,
            author=author,
            content=text,
            clean_content=text,
            created_at=START + timedelta(minutes=number),
            edited_at=None,
            reference=None,
            attachments=[],
            embeds=[],
            jump_url="https://discord.com/x",
        )
        self.messages.append(message)
        return message

    async def _history(self, *, limit: int, after: discord.Object | None, oldest_first: bool):
        assert oldest_first is False
        for message in [m for m in reversed(self.messages) if after is None or m.id > after.id][:limit]:
            yield message


class _World:
    """The dashboard over a fake Discord. in_memory=False is the bot just after a restart."""

    def __init__(self, tmp_path: Path, *, in_memory: bool = True, **config) -> None:
        self.dm = _Talk(discord.DMChannel, DM_ID, recipient=ANN)
        guild = SimpleNamespace(id=7, me=ME)
        self.room = _Talk(discord.TextChannel, ROOM_ID, guild=guild, type="text")
        self.room.channel.name = "general"
        channels = {DM_ID: self.dm.channel, ROOM_ID: self.room.channel}
        guild.get_channel = channels.get

        async def fetch_channel(some_id: int):
            if some_id not in channels:
                raise _not_found()
            return channels[some_id]

        async def fetch_user(some_id: int):
            if some_id != ANN_ID:
                raise _not_found()
            return SimpleNamespace(**vars(ANN), create_dm=AsyncMock(return_value=self.dm.channel), send=self.dm.channel.send)

        self.bot = SimpleNamespace(
            user=ME,
            get_channel=channels.get if in_memory else {}.get,
            fetch_channel=fetch_channel,
            get_user=lambda _id: None,
            fetch_user=fetch_user,
            get_guild=lambda _id: guild,
        )
        self.config = DashboardConfig(enabled=True, auth_token="token", owner_ids={12345}, **config)
        self.audit = AuditStore(str(tmp_path / "audit.db"))
        self.dms = DMStore(str(tmp_path / "dms.db"))
        self.store = MessageStore(str(tmp_path / "messages.db"), retention_days=180, dm_retention_days=30)
        self.services = DashboardServices(self.bot, self.config, self.audit, self.dms, self.store)

    def client(self) -> TestClient:
        app = web.Application()
        app["dashboard_config"] = self.config
        app["session_store"] = SessionStore()
        app["audit_store"] = self.audit
        app["dm_store"] = self.dms
        app["message_store"] = self.store
        setup_routes(app, self.services)
        return TestClient(TestServer(app))

    async def live(self, author: SimpleNamespace, text: str) -> SimpleNamespace:
        """A message as the gateway brings it: its channel does not say who the other person is."""
        message = self.dm.say(author, text)
        await self.services.record_dm_message(SimpleNamespace(**{**vars(message), "channel": MagicMock(spec=discord.DMChannel, id=DM_ID, recipient=None)}))
        return message

    async def views(self) -> list[str]:
        events = (await self.audit.query(page=1, page_size=50))["events"]
        return [e["event_type"] for e in events if e["event_type"].endswith(".view")]


async def _texts(client: TestClient, path: str) -> list[str]:
    response = await client.get(path, headers=AUTH)
    assert response.status == 200, await response.text()
    return [m["content"] for m in (await response.json())["messages"]]


async def test_a_dm_shows_both_sides_under_the_persons_name(tmp_path: Path) -> None:
    world = _World(tmp_path)
    world.dm.say(ANN, "hi")
    world.dm.say(ME, "hello ann")
    async with world.client() as client:
        assert await _texts(client, f"/api/dms/{DM_ID}/messages") == ["hello ann", "hi"]
        threads = (await (await client.get("/api/dms", headers=AUTH)).json())["threads"]
    assert [(t["dm_channel_id"], t["user_id"], t["username"], t["message_count"]) for t in threads] == [(str(DM_ID), str(ANN_ID), "ann", 2)]


async def test_live_messages_from_both_sides_move_the_thread(tmp_path: Path) -> None:
    world = _World(tmp_path, in_memory=False)
    await world.live(ANN, "hi")
    answer = await world.live(ME, "hello ann")
    thread = (await world.store.get_dm_threads())["threads"][0]
    assert (thread["username"], thread["message_count"], thread["last_message_id"]) == ("ann", 2, str(answer.id))


async def test_opening_a_dm_again_repeats_nothing_and_takes_edits(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.live(ME, "thinking...")
    async with world.client() as client:
        world.dm.messages[0].content = "the answer"
        for _ in range(2):
            assert await _texts(client, f"/api/dms/{DM_ID}/messages") == ["the answer"]


async def test_a_refresh_brings_only_what_is_new(tmp_path: Path) -> None:
    world = _World(tmp_path)
    last = world.dm.say(ANN, "one")
    async with world.client() as client:
        await _texts(client, f"/api/dms/{DM_ID}/messages")
        refresh = f"/api/dms/{DM_ID}/messages?page=1&after_id={last.id}"
        assert await _texts(client, refresh) == []
        world.dm.say(ME, "two")
        assert await _texts(client, refresh) == ["two"]
    assert await world.views() == ["dashboard.dm.view"]


@pytest.mark.parametrize("some_id", [DM_ID, ANN_ID])
async def test_right_after_a_restart_a_dm_opens_and_can_be_answered(tmp_path: Path, some_id: int) -> None:
    world = _World(tmp_path, in_memory=False)
    world.dm.say(ANN, "still there?")
    async with world.client() as client:
        assert await _texts(client, f"/api/dms/{some_id}/messages") == ["still there?"]
        sent = await client.post(f"/api/dms/{some_id}/send", headers=AUTH, json={"content": "yes"})
        assert sent.status == 200, await sent.text()
        answer = await client.post("/api/messages/5001/reply", headers=AUTH, json={"content": "always", "channel_id": str(some_id)})
        assert answer.status == 200, await answer.text()
        assert await _texts(client, f"/api/dms/{some_id}/messages") == ["always", "yes", "still there?"]
    assert world.dm.channel.send.await_args.kwargs["reference"] == "the original"


async def test_when_discord_does_not_answer_the_archive_does(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.live(ANN, "kept")
    world.dm.channel.history = MagicMock(side_effect=discord.HTTPException(SimpleNamespace(status=500, reason="down"), "down"))
    async with world.client() as client:
        assert await _texts(client, f"/api/dms/{DM_ID}/messages") == ["kept"]


async def test_nothing_is_kept_when_the_dm_archive_is_off(tmp_path: Path) -> None:
    world = _World(tmp_path, dm_archive_enabled=False)
    await world.live(ANN, "private")
    assert (await world.services.send_dm(ANN_ID, "a reply"))["success"]
    async with world.client() as client:
        assert (await client.get(f"/api/dms/{DM_ID}/messages", headers=AUTH)).status == 403
    assert (await world.store.get_channel_messages(DM_ID))["total"] == 0
    assert (await world.dms.list_threads())["total"] == 0


async def test_a_channel_without_the_server_archive_stays_current(tmp_path: Path) -> None:
    world = _World(tmp_path)
    world.room.say(ANN, "first")
    last = world.room.say(ME, "second")
    async with world.client() as client:
        path = f"/api/channels/{ROOM_ID}/messages"
        assert await _texts(client, path) == ["second", "first"]
        assert await _texts(client, f"{path}?after_id={last.id}") == []
        world.room.say(ANN, "third")
        assert await _texts(client, f"{path}?after_id={last.id}") == ["third"]
        assert await _texts(client, path) == ["third", "second", "first"]
    assert await world.views() == ["dashboard.channel.view"] * 2


@pytest.mark.parametrize(
    ("settings", "pings_everyone"),
    [({}, False), ({"allow_everyone_mentions": True}, True), ({"suppress_mentions": False}, True)],
)
async def test_everyone_is_pinged_only_when_the_settings_say_so(tmp_path: Path, settings: dict, pings_everyone: bool) -> None:
    world = _World(tmp_path, **settings)
    assert (await world.services.send_dm(ANN_ID, "@everyone"))["success"]
    assert (await world.services.send_guild_message(7, ROOM_ID, "@everyone"))["success"]
    assert (await world.services.reply_to_message(5001, ROOM_ID, "@everyone"))["success"]
    calls = world.dm.channel.send.await_args_list + world.room.channel.send.await_args_list
    assert len(calls) == 3
    for call in calls:
        allowed = call.kwargs["allowed_mentions"]
        assert (allowed.everyone, allowed.users, allowed.roles) == (pings_everyone, True, True)


async def test_dms_follow_their_own_time_limit(tmp_path: Path) -> None:
    world = _World(tmp_path)
    old = (datetime.now(UTC) - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    await world.store.insert_message(1, DM_ID, "dm", channel_type="private", author_id=ANN_ID, created_at=old)
    await world.store.insert_message(2, ROOM_ID, "room", channel_type="text", author_id=ANN_ID, created_at=old)
    assert await world.store.cleanup_retention() == 1
    assert (await world.store.get_message_by_discord_id(1))["deleted_at"]
    assert (await world.store.get_message_by_discord_id(2))["deleted_at"] is None


async def test_an_old_talk_still_opens_after_the_cleanup(tmp_path: Path) -> None:
    """The time limit hides old copies, but Discord still has the talk."""
    world = _World(tmp_path)
    world.dm.say(ANN, "long ago").created_at -= timedelta(days=60)
    async with world.client() as client:
        path = f"/api/dms/{DM_ID}/messages"
        assert await _texts(client, path) == ["long ago"]
        assert await world.store.cleanup_retention() == 1
        assert await _texts(client, path) == ["long ago"]


async def test_older_messages_copied_later_do_not_move_a_thread_back(tmp_path: Path) -> None:
    world = _World(tmp_path)
    older, newer = world.dm.say(ANN, "older"), world.dm.say(ANN, "newer")
    for message in (newer, older):
        await world.services.record_dm_message(message)
    thread = (await world.store.get_dm_threads())["threads"][0]
    assert thread["last_message_id"] == str(newer.id)
    assert thread["last_message_at"] == newer.created_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


async def test_new_settings_reach_a_running_dashboard(tmp_path: Path) -> None:
    """A reload stopped half way at the login lifetime, so new time limits never applied."""
    world = _World(tmp_path, host="127.0.0.1", port=0)
    jobs = BackfillJobStore(str(tmp_path / "jobs.db"))
    server = DashboardServer(world.config, world.services, world.audit, world.dms, world.store, jobs, MagicMock())
    await server.start()
    try:
        logins = server.app["session_store"]
        login = logins.create(12345, "csrf")
        await server.hot_reload_config(replace(world.config, session_ttl_hours=24, dm_retention_days=7))
        assert logins.get(login)
        assert logins.ttl_seconds == 24 * 3600
        assert world.store._dm_retention_days == 7
    finally:
        await server.stop()


async def test_the_login_cookie_lasts_as_long_as_the_login(tmp_path: Path) -> None:
    async with _World(tmp_path).client() as client:
        client.app["session_store"].ttl_seconds = 24 * 3600
        response = await client.post("/api/login", json={"auth_token": "token"})
        assert response.cookies["dash_session"]["max-age"] == str(24 * 3600)


async def test_a_locked_database_does_not_end_the_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    stores = [MagicMock(cleanup_retention=AsyncMock(side_effect=[sqlite3.OperationalError("database is locked"), 0])) for _ in range(3)]
    server = DashboardServer(DashboardConfig(), MagicMock(), stores[0], stores[1], stores[2], MagicMock(), MagicMock())
    server._app = {"session_store": SessionStore()}
    monkeypatch.setattr(server_module.asyncio, "sleep", AsyncMock(side_effect=[None, None, server_module.asyncio.CancelledError]))
    await server._cleanup_loop()
    assert [store.cleanup_retention.await_count for store in stores] == [2, 2, 2]


@pytest.mark.parametrize("padding", [0, 185])
async def test_audit_previews_hide_secrets_even_at_the_cut(tmp_path: Path, padding: int) -> None:
    world = _World(tmp_path)
    await world.services.send_dm(ANN_ID, "." * padding + "sk-" + "a1b2c3d4" * 5)
    events = (await world.audit.query(page=1, page_size=10))["events"]
    assert len(events) == 2
    assert "a1b2" not in str(events)


async def test_the_bot_starts_with_live_dms_wired_to_the_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page read one archive while live messages went to another, so the DM list stood still."""
    from bot.core.bot import LLMBot

    monkeypatch.chdir(tmp_path)
    for name, value in {"ENABLED": "true", "AUTH_TOKEN": "token", "PORT": "0", "MESSAGE_DB_PATH": "m.db", "AUDIT_DB_PATH": "a.db", "BACKFILL_DB_PATH": "b.db"}.items():
        monkeypatch.setenv(f"DASHBOARD_{name}", value)
    bot = LLMBot(command_prefix="!", intents=discord.Intents.none(), config={})
    bot._connection.user = ME
    await bot._start_dashboard()
    server = bot._dashboard_server
    try:
        await bot._record_dm_message(_Talk(discord.DMChannel, DM_ID, recipient=None).say(ANN, "hi"))
        assert [t["username"] for t in (await server._message_store.get_dm_threads())["threads"]] == ["ann"]
    finally:
        await server.stop()
