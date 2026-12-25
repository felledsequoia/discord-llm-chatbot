"""The X thread around a linked post, read from fxtwitter's ``/2/conversation/<id>``.
[CA][IV]

One reply holds the linked post, the posts it answers (by anyone) and the replies to
it, the author's own continuation among them. X's logged-out status page used to carry
the same data, but it has been an empty shell since 2026-12-11.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

DEFAULT_MAX_POSTS = 100
DEFAULT_MAX_CHARS = 20000
MIN_THREAD_POSTS = 2


@dataclass
class Post:
    id: str
    handle: str
    name: str
    text: str
    created_at: datetime | None = None
    media: list[str] = field(default_factory=list)  # "photo", "video", "gif"
    quoted: str | None = None  # "@user: text" of a quoted post


@dataclass
class Thread:
    posts: list[Post]
    linked: Post
    truncated: bool = False

    @property
    def url(self) -> str:
        return f"https://x.com/{self.posts[0].handle}/status/{self.posts[0].id}"

    @property
    def one_author(self) -> bool:
        return len({p.handle.lower() for p in self.posts}) == 1

    @property
    def position(self) -> int:
        """1-based place of the linked post."""
        return self.posts.index(self.linked) + 1


# --- fxtwitter status -> Post ---------------------------------------------------


def _node(value: Any, key: str) -> dict[str, Any]:
    inner = value.get(key) if isinstance(value, dict) else None
    return inner if isinstance(inner, dict) else {}


def _body(status: dict[str, Any]) -> str:
    """The post's words. An X Article post has none, so its title and preview stand in."""
    article = _node(status, "article")
    parts = (article.get("title"), article.get("preview_text"))
    return str(status.get("text") or "").strip() or "\n".join(str(p).strip() for p in parts if p)


def _created(status: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(status["created_timestamp"]), tz=UTC)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def to_post(status: Any) -> Post | None:
    """None for a tombstone: a deleted or hidden post comes without an id."""
    if not isinstance(status, dict) or not str(status.get("id") or "").isdigit():
        return None
    author, quote = _node(status, "author"), _node(status, "quote")
    handle = str(author.get("screen_name") or "")
    return Post(
        id=str(status["id"]),
        handle=handle,
        name=str(author.get("name") or handle),
        text=_body(status),
        created_at=_created(status),
        media=[str(m.get("type") or "media") for m in _node(status, "media").get("all") or [] if isinstance(m, dict)],
        quoted=f"@{_node(quote, 'author').get('screen_name') or 'unknown'}: {_body(quote)}" if _body(quote) else None,
    )


def _own_followups(payload: dict[str, Any], linked: Post, known: set[str]) -> list[Post]:
    """The author's own posts further down, picked out of everybody's replies.

    An answer is always newer than what it answers, so one pass in time order finds
    them, also when the author answered one post several times. fxtwitter's own
    ``/2/thread/`` follows a single branch there and gave 3 posts of 23.
    """
    replies = [(p, _node(s, "replying_to").get("status")) for s in payload.get("replies") or [] if (p := to_post(s))]
    seen, found = set(known), []
    for post, parent in sorted(replies, key=lambda reply: int(reply[0].id)):
        if parent in seen and post.id not in seen and post.handle.lower() == linked.handle.lower():
            seen.add(post.id)
            found.append(post)
    return found


def thread_from_fx(payload: Any, *, max_posts: int = DEFAULT_MAX_POSTS) -> Thread | None:
    """The linked post with what surrounds it, or None for a post on its own."""
    linked = to_post(_node(payload, "status"))
    if linked is None:
        return None
    posts = [p for status in payload.get("thread") or [] if (p := to_post(status))]
    posts += _own_followups(payload, linked, {p.id for p in posts})
    posts.sort(key=lambda p: int(p.id))  # ids grow with time; the reply lists the earlier posts in any order
    # Earlier posts are what the linked one answers; later ones count only from its author.
    chain = [p for p in posts if int(p.id) <= int(linked.id) or p.handle.lower() == linked.handle.lower()]
    linked = next((p for p in chain if p.id == linked.id), None)
    if linked is None or len(chain) < MIN_THREAD_POSTS:
        return None
    kept = chain[:max_posts] if linked in chain[:max_posts] else [*chain[: max_posts - 1], linked]
    return Thread(posts=kept, linked=linked, truncated=len(chain) > len(kept))


# --- rendering ------------------------------------------------------------------


def _render_post(index: int, thread: Thread) -> str:
    post, total = thread.posts[index - 1], len(thread.posts)
    mark = " (the linked post)" if post is thread.linked and (index > 1 or not thread.one_author) else ""
    who = "" if thread.one_author else f"@{post.handle}: "
    lines = [f"[{index}/{total}]{mark} {who}{post.text}".rstrip()]
    if post.media:
        lines.append(f"({len(post.media)} attached: {', '.join(sorted(set(post.media)))})")
    if post.quoted:
        lines.append(f"(quoting {post.quoted})")
    return "\n".join(lines)


def _header(thread: Thread, *, skip_linked: bool) -> str:
    linked, total = thread.linked, len(thread.posts)
    kind = f"X thread by @{linked.handle} ({linked.name})" if thread.one_author else "X conversation"
    if skip_linked:
        return f"The post above is [{thread.position}/{total}] of an {kind}. The other posts:"
    if thread.one_author:
        first = thread.posts[0].created_at
        when = f", posted {first:%d %b %Y}" if first else ""
        return f"{kind}, {total} posts{when}. {thread.url}"
    return f"{kind}, {total} posts. [{thread.position}/{total}] is the linked one, by @{linked.handle} ({linked.name})."


def render_thread(thread: Thread, *, max_chars: int = DEFAULT_MAX_CHARS, skip_linked: bool = False) -> str:
    """Numbered plain text for the model. The linked post always makes the cut.

    ``skip_linked`` leaves the linked post out, for when its own text and media
    have already been written out above.
    """
    header = _header(thread, skip_linked=skip_linked)
    blocks = {i: _render_post(i, thread) for i in range(1, len(thread.posts) + 1)}
    if skip_linked:
        del blocks[thread.position]
    used = len(header) + (0 if skip_linked else len(blocks[thread.position]))
    body: list[str] = []
    for index, block in blocks.items():
        if index != thread.position or skip_linked:
            if used + len(block) > max_chars:
                continue
            used += len(block) + 2
        body.append(block)
    if left_out := len(blocks) - len(body):
        body.append(f"[{left_out} posts left out for length]")
    if thread.truncated:
        body.append("[the thread goes on past these posts]")
    return header + "\n\n" + "\n\n".join(body)
