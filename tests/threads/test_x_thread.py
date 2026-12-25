"""The thread around a linked X post, from fxtwitter's v2 reply (bot/threads/x_thread.py)."""

from __future__ import annotations

from bot.threads.x_thread import render_thread, thread_from_fx


def _post(i: int, who: str = "ann", text: str | None = None, to: int | None = None, **extra) -> dict:
    """Post ``i``, which answers post ``to`` (the one before it by default)."""
    parent = {"screen_name": "someone", "status": str(1000 + (to or i - 1))}
    author = {"screen_name": who, "name": who.title()}
    return {"type": "status", "id": str(1000 + i), "text": f"post {i}" if text is None else text, "author": author, "created_timestamp": 1766620800, "replying_to": parent, **extra}


def _payload(linked: int, posts: list[dict]) -> dict:
    """As fxtwitter answers: what leads to the linked post is the thread, the rest are replies."""
    at = next(n for n, p in enumerate(posts) if p.get("id") == str(1000 + linked))
    return {"code": 200, "status": posts[at], "thread": posts[: at + 1], "replies": posts[at + 1 :]}


def test_author_thread_keeps_order_and_marks_the_linked_post() -> None:
    thread = thread_from_fx(_payload(2, [_post(1), _post(2), _post(3)]))
    assert thread is not None and thread.one_author and thread.position == 2
    text = render_thread(thread)
    assert text.index("[1/3] post 1") < text.index("[2/3] (the linked post) post 2") < text.index("[3/3] post 3")
    assert "X thread by @ann (Ann), 3 posts, posted 25 Dec 2025. https://x.com/ann/status/1001" in text


def test_a_lone_or_dead_post_is_no_thread() -> None:
    assert thread_from_fx(_payload(1, [_post(1)])) is None
    assert thread_from_fx({"code": 404, "status": {"type": "tombstone", "reason": "private"}, "thread": None}) is None
    assert thread_from_fx({"code": 404, "status": None, "thread": None}) is None
    assert thread_from_fx("nope") is None


def test_only_the_authors_own_continuation_is_kept() -> None:
    gone = {"type": "tombstone", "reason": "deleted"}
    thanks_to_a_fan = _post(5, to=3)
    thread = thread_from_fx(_payload(1, [gone, _post(1), gone, _post(2), _post(3, "fan", to=2), _post(4, "troll", to=1), thanks_to_a_fan, _post(6, to=2)]))
    assert thread is not None and [p.text for p in thread.posts] == ["post 1", "post 2", "post 6"]


def test_a_forked_thread_is_read_whole_and_in_time_order() -> None:
    forked = [_post(1), _post(5, to=4), _post(4, to=1), _post(3, to=2), _post(2, to=1)]
    thread = thread_from_fx(_payload(1, forked))
    assert thread is not None and [p.text for p in thread.posts] == [f"post {i}" for i in range(1, 6)]


def test_a_post_listed_twice_is_shown_once() -> None:
    payload = _payload(2, [_post(1), _post(2), _post(3)])
    payload["replies"] += [_post(2), _post(3)]
    thread = thread_from_fx(payload)
    assert thread is not None and [p.text for p in thread.posts] == ["post 1", "post 2", "post 3"]


def test_a_reply_shows_who_it_answers() -> None:
    thread = thread_from_fx(_payload(2, [_post(1, "bob", "is water wet"), _post(2)]))
    assert thread is not None and not thread.one_author
    text = render_thread(thread)
    assert "[1/2] @bob: is water wet" in text and "[2/2] (the linked post) @ann: post 2" in text
    assert "[2/2] is the linked one, by @ann" in text


def test_a_conversation_reads_from_the_first_post_on() -> None:
    payload = _payload(3, [_post(1, "bob"), _post(2, "cat"), _post(3), _post(4)])
    payload["thread"] = [payload["thread"][n] for n in (1, 0, 2)]
    thread = thread_from_fx(payload)
    assert thread is not None and [p.handle for p in thread.posts] == ["bob", "cat", "ann", "ann"] and thread.position == 3


def test_the_linked_post_survives_both_limits() -> None:
    posts = [_post(i, text=f"post {i} " + "x" * 100) for i in range(1, 11)]
    capped = thread_from_fx(_payload(9, posts), max_posts=3)
    assert capped is not None and [p.id for p in capped.posts] == ["1001", "1002", "1009"] and capped.truncated
    assert "[the thread goes on past these posts]" in render_thread(capped)
    whole = thread_from_fx(_payload(9, posts))
    assert whole is not None
    text = render_thread(whole, max_chars=500)
    assert "(the linked post) post 9" in text and "posts left out for length]" in text and len(text) < 700


def test_skip_linked_leaves_only_the_other_posts() -> None:
    thread = thread_from_fx(_payload(1, [_post(1), _post(2)]))
    assert thread is not None
    text = render_thread(thread, skip_linked=True)
    assert "post 2" in text and "post 1" not in text
    assert text.startswith("The post above is [1/2] of an X thread by @ann")


def test_media_quotes_and_articles_are_named() -> None:
    media = {"all": [{"type": "photo"}, {"type": "video"}]}
    quote = {"text": "", "author": {"screen_name": "xcreators"}, "article": {"title": "How to write", "preview_text": "Start here"}}
    thread = thread_from_fx(_payload(1, [_post(1, media=media), _post(2, quote=quote), _post(3, text="", article={"title": "My article"})]))
    assert thread is not None
    text = render_thread(thread)
    assert "(2 attached: photo, video)" in text
    assert "(quoting @xcreators: How to write\nStart here)" in text
    assert "[3/3] My article" in text
