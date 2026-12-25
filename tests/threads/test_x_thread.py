"""The thread around a linked X post, from fxtwitter's v2 reply (bot/threads/x_thread.py)."""

from __future__ import annotations

from bot.threads.x_thread import render_thread, thread_from_fx


def _post(i: int, who: str = "ann", text: str | None = None, **extra) -> dict:
    return {"type": "status", "id": str(1000 + i), "text": f"post {i}" if text is None else text, "author": {"screen_name": who, "name": who.title()}, "created_timestamp": 1766620800, **extra}


def _payload(linked: int, posts: list[dict]) -> dict:
    return {"code": 200, "status": next(p for p in posts if p.get("id") == str(1000 + linked)), "thread": posts}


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


def test_deleted_posts_and_later_replies_by_others_are_left_out() -> None:
    gone = {"type": "tombstone", "reason": "deleted"}
    thread = thread_from_fx(_payload(1, [_post(1), gone, _post(2, "troll"), _post(3)]))
    assert thread is not None and [p.text for p in thread.posts] == ["post 1", "post 3"]


def test_a_reply_shows_who_it_answers() -> None:
    thread = thread_from_fx(_payload(2, [_post(1, "bob", "is water wet"), _post(2)]))
    assert thread is not None and not thread.one_author
    text = render_thread(thread)
    assert "[1/2] @bob: is water wet" in text and "[2/2] (the linked post) @ann: post 2" in text
    assert "[2/2] is the linked one, by @ann" in text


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
