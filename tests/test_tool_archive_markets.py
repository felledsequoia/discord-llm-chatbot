"""Tests for search_chat_history, convert_currency and get_price tools [IV][SFT][REH]."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from bot.server_archive.models import ArchiveSearchResult
from bot.tools import ToolContext
from bot.tools.builtins import markets
from bot.tools.registry import execute_tool

# ── search_chat_history ──────────────────────────────────────────────────────


def _result(message_id: str, channel_id: str, snippet: str = "knicks in 5", author: str = "Dre") -> ArchiveSearchResult:
    return ArchiveSearchResult.from_row(
        {
            "message_id": message_id,
            "guild_id": "1",
            "channel_id": channel_id,
            "thread_id": None,
            "author_id": "21",
            "author_name": author,
            "channel_name": "general" if channel_id == "10" else "staff",
            "content": snippet,
            "clean_content": snippet,
            "snippet": snippet,
            "created_at": "2026-10-12T20:00:00+00:00",
            "jump_url": None,
            "score": 0.0,
        }
    )


def _archive_ctx(
    visible_channels: set[int],
    *,
    asked_in: int = 10,
    roles: dict[str, set[int]] | None = None,
    threads: dict[int, object] | None = None,
) -> ToolContext:
    """A question from someone who can read ``visible_channels``.

    ``roles``: the channels each role can read. Default: one role that reads what the asker reads.
    """
    asker = SimpleNamespace(id=5)
    roles = roles or {"member": visible_channels}

    def channel(cid: int):
        if cid in (threads or {}):
            return threads[cid]

        def permissions_for(who):
            allowed = cid in (visible_channels if who is asker else roles[who.id])
            return SimpleNamespace(view_channel=allowed, read_message_history=allowed)

        return SimpleNamespace(id=cid, permissions_for=permissions_for)

    guild = MagicMock()
    guild.id = 1
    guild.me.id = 77
    guild.roles = [SimpleNamespace(id=name, is_bot_managed=lambda name=name: name.endswith("bot")) for name in roles]
    guild.get_channel_or_thread.side_effect = channel
    message = SimpleNamespace(id=999, guild=guild, author=asker, channel=channel(asked_in))
    return ToolContext(message=message, config={})


async def test_chat_history_hides_channels_the_asker_cannot_read(monkeypatch):
    found = [_result("1", "10"), _result("2", "11", "secret staff stuff"), _result("999", "10", "the question itself")]
    search = AsyncMock(return_value=found)
    monkeypatch.setattr("bot.server_archive.search_archive", search)
    result = await execute_tool("search_chat_history", {"query": "knicks", "author": "dre"}, _archive_ctx({10}))
    assert result.ok
    assert "knicks in 5" in result.content and "[2026-10-12] Dre in #general" in result.content
    assert "secret" not in result.content and "the question itself" not in result.content
    assert search.await_args.kwargs["author_name"] == "dre"


async def test_chat_history_author_mention_becomes_author_id(monkeypatch):
    search = AsyncMock(return_value=[_result("1", "10")])
    monkeypatch.setattr("bot.server_archive.search_archive", search)
    await execute_tool("search_chat_history", {"query": "arsenal", "author": "<@161959731450085378>"}, _archive_ctx({10}))
    assert search.await_args.kwargs["author_id"] == "161959731450085378"
    assert search.await_args.kwargs["author_name"] is None


async def test_chat_history_sanitises_mentions(monkeypatch):
    text = "yo <@123> and @everyone"
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[_result("1", "10", text)]))
    result = await execute_tool("search_chat_history", {"query": "yo"}, _archive_ctx({10}))
    assert "<@123>" not in result.content and "@everyone" not in result.content


async def test_chat_history_does_not_bring_staff_talk_to_the_main_channel(monkeypatch):
    """The asker may read both, but the answer is read by everyone where the question was asked."""
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[_result("1", "10"), _result("2", "11", "knicks ban vote")]))
    roles = {"member": {10}, "staff": {10, 11}}
    in_main = await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10, 11}, asked_in=10, roles=roles))
    assert "knicks in 5" in in_main.content and "ban vote" not in in_main.content
    in_staff = await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10, 11}, asked_in=11, roles=roles))
    assert "knicks in 5" in in_staff.content and "ban vote" in in_staff.content


async def test_chat_history_a_bots_role_is_nobody_reading_along(monkeypatch):
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[_result("1", "12")]))
    roles = {"member": {10, 12}, "music bot": {10}}
    assert "knicks in 5" in (await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10, 12}, roles=roles))).content


class _PrivateThread(discord.Thread):
    def __init__(self, thread_id: int) -> None:
        self.id = thread_id
        self._type = discord.ChannelType.private_thread

    def permissions_for(self, _who):  # Discord's answer for the channel around it
        return SimpleNamespace(view_channel=True, read_message_history=True)


async def test_chat_history_private_threads_stay_private(monkeypatch):
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[_result("1", "13")]))
    threads = {13: _PrivateThread(13)}
    outside = await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10}, asked_in=10, threads=threads))
    assert "knicks in 5" not in outside.content
    inside = await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10}, asked_in=13, threads=threads))
    assert "knicks in 5" in inside.content


async def test_chat_history_shows_whole_messages(monkeypatch):
    """The model got ten words around the match, which often left out what was said about it."""
    text = "knicks " + "and then this happened " * 15
    found = _result("1", "10", text.strip())
    found.snippet = "[knicks] and then this happened and then…"
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[found]))
    result = await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10}))
    assert text.strip() in result.content


async def test_chat_history_takes_the_closest_when_only_the_question_has_every_word(monkeypatch):
    """The question is archived as it arrives, so it always turns up itself."""

    async def search(_query, *, any_word, **_kwargs):
        return [_result("999", "10", "did anyone say knicks trade")] + ([_result("1", "10")] if any_word else [])

    monkeypatch.setattr("bot.server_archive.search_archive", search)
    result = await execute_tool("search_chat_history", {"query": "knicks trade"}, _archive_ctx({10}))
    assert "No message has all of these words" in result.content
    assert "knicks in 5" in result.content and "did anyone" not in result.content


async def test_chat_history_does_not_widen_when_something_fits(monkeypatch):
    search = AsyncMock(return_value=[_result("1", "10")])
    monkeypatch.setattr("bot.server_archive.search_archive", search)
    result = await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10}))
    assert "No message has all" not in result.content
    assert [call.kwargs["any_word"] for call in search.await_args_list] == [False]


async def test_chat_history_leaves_out_the_bots_own_answers_unless_asked(monkeypatch):
    own, person = _result("1", "10", author="Ronin"), _result("2", "10")
    own.author_id = "77"
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[own, person]))
    assert "Ronin" not in (await execute_tool("search_chat_history", {"query": "knicks"}, _archive_ctx({10}))).content
    assert "Ronin" in (await execute_tool("search_chat_history", {"query": "knicks", "author": "Ronin"}, _archive_ctx({10}))).content


async def test_chat_history_needs_a_server_and_query():
    assert not (await execute_tool("search_chat_history", {"query": "x"}, ToolContext())).ok
    assert not (await execute_tool("search_chat_history", {"query": " "}, _archive_ctx({10}))).ok


async def test_chat_history_no_matches(monkeypatch):
    monkeypatch.setattr("bot.server_archive.search_archive", AsyncMock(return_value=[]))
    result = await execute_tool("search_chat_history", {"query": "nothing", "author": "dre"}, _archive_ctx({10}))
    assert result.ok and "No messages from dre" in result.content


# ── markets ──────────────────────────────────────────────────────────────────


def _fake_api(responses: dict[str, object]):
    async def fake(url, params=None):
        for key, value in responses.items():
            if key in url:
                return value(params) if callable(value) else value
        return None

    return fake


async def test_convert_fiat_uses_ecb_rate(monkeypatch):
    monkeypatch.setattr(markets, "_get_json", _fake_api({"frankfurter": {"base": "CAD", "date": "2026-10-16", "rates": {"GBP": 0.52956}}}))
    result = await execute_tool("convert_currency", {"amount": 10, "from_currency": "cad", "to_currency": "GBP"}, ToolContext())
    assert result.ok and "10.00 CAD = 5.30 GBP" in result.content and "2026-10-16" in result.content


async def test_convert_crypto_to_fiat(monkeypatch):
    def price(params):
        return {"bitcoin": {"usd": 80000.0}}

    def fx(params):
        return {"rates": {"USD": 1.25}}  # 1 GBP = 1.25 USD

    monkeypatch.setattr(markets, "_get_json", _fake_api({"simple/price": price, "frankfurter": fx}))
    result = await execute_tool("convert_currency", {"amount": 0.5, "from_currency": "BTC", "to_currency": "GBP"}, ToolContext())
    assert result.ok and "= 32,000.00 GBP" in result.content


async def test_convert_rejects_junk_codes():
    result = await execute_tool("convert_currency", {"from_currency": "../x", "to_currency": "GBP"}, ToolContext())
    assert not result.ok


async def test_convert_unsupported_currency(monkeypatch):
    monkeypatch.setattr(markets, "_get_json", AsyncMock(return_value=None))
    result = await execute_tool("convert_currency", {"from_currency": "XYZ", "to_currency": "GBP"}, ToolContext())
    assert not result.ok


async def test_stock_price(monkeypatch):
    meta = {"regularMarketPrice": 343.46, "regularMarketChangePercent": 0.427, "currency": "USD", "shortName": "Apple Inc."}
    monkeypatch.setattr(markets, "_get_json", _fake_api({"finance.yahoo": {"chart": {"result": [{"meta": meta}]}}}))
    result = await execute_tool("get_price", {"symbol": "aapl"}, ToolContext())
    assert result.ok and "Apple Inc. (AAPL): 343.46 USD, +0.43% today" in result.content


async def test_crypto_price_via_search(monkeypatch):
    monkeypatch.setattr(
        markets,
        "_get_json",
        _fake_api(
            {
                "search": {"coins": [{"id": "sui", "name": "Sui", "symbol": "SUI"}]},
                "simple/price": {"sui": {"usd": 3.5, "usd_24h_change": -2.0}},
            }
        ),
    )
    result = await execute_tool("get_price", {"symbol": "SUI", "asset_type": "crypto"}, ToolContext())
    assert result.ok and "Sui (SUI): $3.50, -2.00% in 24h" in result.content


async def test_known_coin_defaults_to_crypto(monkeypatch):
    monkeypatch.setattr(markets, "_get_json", _fake_api({"simple/price": {"bitcoin": {"usd": 82514}}}))
    result = await execute_tool("get_price", {"symbol": "BTC"}, ToolContext())
    assert result.ok and "$82,514.00" in result.content
