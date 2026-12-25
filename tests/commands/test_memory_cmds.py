"""Tests for the MemoryCommands cog."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bot.commands.memory_cmds import MemoryCommands
from bot.memory import profiles
from bot.memory import service as service_module
from bot.memory.persistent_store import PersistentMemoryStore
from bot.memory.service import CuratedMemoryService


@pytest.fixture
def mock_bot():
    """Fixture for a mocked bot object."""
    bot = MagicMock()
    bot.router = AsyncMock()
    bot.wait_for = AsyncMock()
    return bot


@pytest.fixture
def mock_ctx(mock_bot):
    """Fixture for a mocked context object."""
    ctx = MagicMock()
    ctx.author = MagicMock()
    ctx.author.id = 12345
    ctx.author.name = "TestUser"
    ctx.guild = MagicMock()
    ctx.guild.id = 54321
    ctx.send = AsyncMock()
    ctx.send_help = AsyncMock()
    ctx.bot = mock_bot
    return ctx


@pytest.fixture
def memory_cog(mock_bot):
    """Fixture for the MemoryCommands cog."""
    cog = MemoryCommands(mock_bot)
    # Patch the config to avoid loading a real file
    cog.config = {"MAX_MEMORIES": 50, "MAX_SERVER_MEMORIES": 100}
    return cog


@pytest.fixture
async def saved(tmp_path, monkeypatch):
    """The real memory service on an empty store; ``saved()`` lists what the user has."""
    service = CuratedMemoryService()
    service.enabled = True
    service.store = PersistentMemoryStore(tmp_path / "memory.db")
    monkeypatch.setattr(service_module, "_memory_service", service)
    monkeypatch.setattr("bot.config.load_config", lambda: {"USER_PROFILE_DIR": tmp_path / "profiles"})
    monkeypatch.setattr(profiles, "user_cache", {})

    async def _saved(user_id: str = "12345") -> list[str]:
        return [r.text for r in await service.list_user_memories(user_id)]

    return _saved


def _said(ctx) -> str:
    return str(ctx.send.await_args.args[0])


async def _type(cog, ctx, command: str, **kwargs) -> str:
    """Run a command as the user; returns the bot's last message."""
    await getattr(cog, command).callback(cog, ctx, **kwargs)
    return _said(ctx) if ctx.send.await_args.args else ""


@pytest.mark.parametrize("add", ["add_memory_cmd", "memory_add_direct"])
async def test_both_ways_to_add_save_where_the_bot_looks(memory_cog, mock_ctx, saved, add) -> None:
    """`!memory add` used to write to a list that no reply ever read."""
    assert "✅ Memory saved. ID: `" in await _type(memory_cog, mock_ctx, add, content="  i play the cello ")
    assert await saved() == ["i play the cello"]


@pytest.mark.parametrize(
    ("content", "why"),
    [
        ("   ", "cannot be empty"),
        ("x" * 2001, "too long"),
        ("my password is hunter2 dont tell", "looks like a secret"),
        ("I PLAY  the cello", "already have"),
    ],
)
async def test_what_can_not_be_saved_says_why(memory_cog, mock_ctx, saved, content, why) -> None:
    await _type(memory_cog, mock_ctx, "add_memory_cmd", content="i play the cello")
    said = await _type(memory_cog, mock_ctx, "add_memory_cmd", content=content)
    assert said.startswith("❌") and why in said
    assert await saved() == ["i play the cello"]


async def test_adding_while_memory_is_off_says_so(memory_cog, mock_ctx, saved, monkeypatch) -> None:
    monkeypatch.setattr(CuratedMemoryService, "user_allows_memory", staticmethod(lambda user_id: False))
    assert "`!memory-enable`" in await _type(memory_cog, mock_ctx, "add_memory_cmd", content="i play the cello")
    assert await saved() == []


async def test_a_save_that_fails_says_so(memory_cog, mock_ctx, saved, monkeypatch) -> None:
    monkeypatch.setattr(service_module._memory_service.store, "upsert_memory", AsyncMock(side_effect=OSError("disk is full")))
    assert await _type(memory_cog, mock_ctx, "add_memory_cmd", content="won't save") == "❌ Failed to save memory. Please try again."


async def test_list_shows_the_newest_memories_with_their_ids(memory_cog, mock_ctx, saved) -> None:
    assert "don't have any" in await _type(memory_cog, mock_ctx, "list_memories_cmd")
    for text in ("i play the cello", "i collect stamps", "i restore radios"):
        await _type(memory_cog, mock_ctx, "add_memory_cmd", content=text)
    await _type(memory_cog, mock_ctx, "list_memories_cmd", limit=2)
    fields = mock_ctx.send.await_args.kwargs["embed"].fields
    assert [f.value for f in fields] == ["They said: i restore radios", "They said: i collect stamps"]
    newest = (await service_module.list_user_memories("12345"))[0]
    assert newest.memory_id[:8] in fields[0].name


async def test_clear_deletes_everything_after_a_yes(memory_cog, mock_ctx, saved, tmp_path) -> None:
    old = tmp_path / "profiles" / "12345.json"
    old.parent.mkdir()
    profiles.save_profile({**profiles.default_profile("12345"), "memories": ["an old note about Quagmire"]})
    profiles.save_profile(profiles.get_profile("12345"))  # now the backup copy has the note too
    assert all("Quagmire" in p.read_text() for p in (old, old.with_name("12345.json.bak")))
    await _type(memory_cog, mock_ctx, "add_memory_cmd", content="i play the cello")

    assert await _type(memory_cog, mock_ctx, "clear_memories_cmd") == "✅ Wiped 1 durable memories."
    assert await saved() == []
    assert not any("Quagmire" in p.read_text() for p in old.parent.iterdir())


async def test_clear_without_a_yes_keeps_everything(memory_cog, mock_ctx, saved) -> None:
    await _type(memory_cog, mock_ctx, "add_memory_cmd", content="i play the cello")
    mock_ctx.bot.wait_for.side_effect = asyncio.TimeoutError
    mock_ctx.send.return_value = confirm_msg = AsyncMock()
    await _type(memory_cog, mock_ctx, "clear_memories_cmd")
    confirm_msg.edit.assert_called_once_with(content="Memory clear cancelled due to timeout.")
    assert await saved() == ["i play the cello"]


@pytest.mark.asyncio
async def test_memory_group_no_subcommand(memory_cog, mock_ctx) -> None:
    """Verify that the help command is sent when no subcommand is given."""
    mock_ctx.invoked_subcommand = None
    await memory_cog.memory_group.callback(memory_cog, mock_ctx)
    mock_ctx.send_help.assert_called_once_with(mock_ctx.command)


# --- Server Memory Command Tests ---


@pytest.fixture
def mock_admin_ctx(mock_ctx):
    """Fixture for a mocked context with admin permissions."""
    mock_ctx.author.guild_permissions.administrator = True
    return mock_ctx


@pytest.mark.asyncio
async def test_server_memory_add_success(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    """Verify an admin can successfully add a server memory."""
    mock_get = MagicMock(return_value={"memories": []})
    mock_save = MagicMock(return_value=True)
    monkeypatch.setattr("bot.commands.memory_cmds.get_server_profile", mock_get)
    monkeypatch.setattr("bot.commands.memory_cmds.save_server_profile", mock_save)

    content = "This is a new server memory."
    await memory_cog.server_memory_add.callback(memory_cog, mock_admin_ctx, content=content)

    mock_get.assert_called_once_with(str(mock_admin_ctx.guild.id), mock_admin_ctx.guild.name)
    mock_save.assert_called_once()
    saved_profile = mock_save.call_args[0][1]
    assert len(saved_profile["memories"]) == 1
    assert saved_profile["memories"][0]["content"] == content
    mock_admin_ctx.send.assert_called_once_with("✅ Server memory added! There are now 1 server memories.")


@pytest.mark.asyncio
async def test_server_memory_list_success(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    """Verify an admin can successfully list server memories."""
    memories = [{"content": "server memory 1"}]
    mock_get = MagicMock(return_value={"memories": memories})
    monkeypatch.setattr("bot.commands.memory_cmds.get_server_profile", mock_get)

    await memory_cog.server_memory_list.callback(memory_cog, mock_admin_ctx)

    mock_get.assert_called_once_with(str(mock_admin_ctx.guild.id))
    mock_admin_ctx.send.assert_called_once()
    assert isinstance(mock_admin_ctx.send.call_args[1]["embed"], discord.Embed)


@pytest.mark.asyncio
async def test_server_memory_list_no_memories(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    """Verify the response when a server has no memories."""
    mock_get = MagicMock(return_value={"memories": []})
    monkeypatch.setattr("bot.commands.memory_cmds.get_server_profile", mock_get)

    await memory_cog.server_memory_list.callback(memory_cog, mock_admin_ctx)

    mock_admin_ctx.send.assert_called_once_with("No server memories found. Use `!server-memory add <content>` to add one!")


@pytest.mark.asyncio
async def test_server_memory_clear_confirmed(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    """Verify that server memories are cleared after admin confirmation."""
    mock_get = MagicMock(return_value={"memories": [{"content": "a memory"}]})
    mock_save = MagicMock(return_value=True)
    monkeypatch.setattr("bot.commands.memory_cmds.get_server_profile", mock_get)
    monkeypatch.setattr("bot.commands.memory_cmds.save_server_profile", mock_save)

    mock_admin_ctx.bot.wait_for.return_value = MagicMock()

    await memory_cog.server_memory_clear.callback(memory_cog, mock_admin_ctx)

    saved_profile = mock_save.call_args[0][1]
    assert saved_profile["memories"] == []
    mock_admin_ctx.send.assert_called_with("✅ Successfully cleared 1 server memories.")


@pytest.mark.asyncio
async def test_memory_distill_once_starts_background_task(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class FakeDistiller:
        async def run_once(self):
            started.set()
            await release.wait()
            return {
                "scanned_count": 7,
                "candidate_count": 3,
                "accepted_count": 2,
                "rejected_count": 1,
                "merged_count": 1,
                "dry_run": False,
            }

    fake = FakeDistiller()
    monkeypatch.setattr("bot.commands.memory_cmds.get_memory_distiller", AsyncMock(return_value=fake))

    await memory_cog.memory_distill_once.callback(memory_cog, mock_admin_ctx)
    await started.wait()

    assert mock_admin_ctx.send.call_args_list[0].kwargs["embed"].title == "Memory Distillation Started"
    assert memory_cog._distill_once_tasks[str(mock_admin_ctx.guild.id)] is not None
    assert not memory_cog._distill_once_tasks[str(mock_admin_ctx.guild.id)].done()

    release.set()
    await asyncio.sleep(0)

    complete_embeds = [call.kwargs.get("embed") for call in mock_admin_ctx.send.call_args_list if call.kwargs.get("embed")]
    assert any(embed.title == "Memory Distillation Complete" for embed in complete_embeds)


@pytest.mark.asyncio
async def test_memory_distill_status_command_sends_embed(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    class FakeDistiller:
        def __init__(self) -> None:
            self.dry_run = True

        async def get_status(self, guild_id=None):
            return {
                "enabled": True,
                "dry_run": True,
                "started": False,
                "backlog": 12,
                "batch_size": 200,
                "interval_seconds": 900,
                "last_run": {
                    "scanned_count": 12,
                    "candidate_count": 10,
                    "accepted_count": 7,
                    "rejected_count": 3,
                    "merged_count": 2,
                },
            }

    fake = FakeDistiller()
    monkeypatch.setattr("bot.commands.memory_cmds.get_memory_distiller", AsyncMock(return_value=fake))

    await memory_cog.memory_distill_status.callback(memory_cog, mock_admin_ctx)

    mock_admin_ctx.send.assert_called_once()
    embed = mock_admin_ctx.send.call_args.kwargs["embed"]
    assert isinstance(embed, discord.Embed)
    assert embed.title == "Memory Distiller Status"
    field_values = {field.name: field.value for field in embed.fields}
    assert field_values["Scanned"] == "12"
    assert field_values["Skipped early"] == "2"
    assert field_values["Candidate rejected"] == "1"
    assert field_values["Accepted"] == "7"
    assert field_values["Merged"] == "2"
    assert field_values["Running"] == "False"


@pytest.mark.asyncio
async def test_memory_distill_dryrun_toggle(memory_cog, mock_admin_ctx, monkeypatch) -> None:
    class FakeDistiller:
        def __init__(self) -> None:
            self.dry_run = True

        def set_dry_run(self, enabled: bool) -> None:
            self.dry_run = enabled

    fake = FakeDistiller()
    monkeypatch.setattr("bot.commands.memory_cmds.get_memory_distiller", AsyncMock(return_value=fake))

    await memory_cog.memory_distill_dryrun.callback(memory_cog, mock_admin_ctx, mode="off")

    assert fake.dry_run is False
    mock_admin_ctx.send.assert_called_once_with("✅ Memory distiller dry-run set to `False`.")


@pytest.mark.asyncio
async def test_server_memory_group_no_subcommand(memory_cog, mock_admin_ctx) -> None:
    """Verify help is sent when no server-memory subcommand is given."""
    mock_admin_ctx.invoked_subcommand = None
    await memory_cog.server_memory_group.callback(memory_cog, mock_admin_ctx)
    mock_admin_ctx.send_help.assert_called_once_with(mock_admin_ctx.command)
