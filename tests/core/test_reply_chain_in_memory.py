"""A reply chain is read from the messages the bot remembers, not from Discord. [PA]"""

from tests.live_bot import AT_BOT, BOT, CHANNEL, MEMBER, SERVER, _message

# Live, one reply chain in a hundred reaches back further than this.
A_BUSY_DAY = 1565


def _reply_to(message_id: int) -> dict:
    return {"type": 19, "message_reference": {"message_id": str(message_id), "channel_id": str(CHANNEL), "guild_id": str(SERVER)}}


async def test_an_old_reply_chain_needs_no_request(live_bot, monkeypatch) -> None:
    """Each message the bot no longer held cost a request to Discord before the model started."""
    state, request, reads = live_bot.bot._connection, live_bot.request, []

    async def noting_reads(route, **kwargs):
        reads.extend([route.url] if route.method == "GET" else [])
        return await request(route, **kwargs)

    monkeypatch.setattr(live_bot.bot.http, "request", noting_reads)
    await live_bot.type("the grey cat is called bob", by=MEMBER)
    question = state._messages[-1]
    answer = _message(BOT, "nice name", CHANNEL, **_reply_to(question.id))
    state._messages.extend(state.create_message(channel=question.channel, data=_message(MEMBER, "hi", CHANNEL)) for _ in range(A_BUSY_DAY))

    await live_bot.type(f"{AT_BOT} what is it called?", by=MEMBER, **_reply_to(int(answer["id"])), referenced_message=answer)

    assert reads == []
    assert "the grey cat is called bob" in str(live_bot.asked)
