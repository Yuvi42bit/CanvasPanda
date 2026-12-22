"""Functions that fetch classes, assignments and announcements from live Canvas.

These are used by sync.py. They are not the chat bot's tools: the bot reads the
saved parsed.db instead.

`course` is a Canvas course id, an alias ("bio") or part of a class name.
`since` is a datetime or ISO date string; None means everything.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

from . import db
from .api import CanvasClient, get_client

Item = dict[str, Any]


# --- public tools ------------------------------------------------------------

def get_courses(client: CanvasClient | None = None) -> list[Item]:
    """Active classes. Ones Canvas hides by date come back nameless; skip them."""
    client = client or get_client()
    return [
        {
            "course_id": c["id"],
            # `name` is your personal nickname when original_name is present.
            "official_name": c.get("original_name") or c["name"],
            "nickname": c["name"] if c.get("original_name") else None,
            "course_code": c.get("course_code"),
        }
        for c in client.get_all("/courses", {"enrollment_state": "active"})
        if c.get("name")
    ]


def get_announcements(
    course: int | str,
    since: datetime | str | None = None,
    *,
    client: CanvasClient | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[Item]:
    """Announcements in a class posted on or after `since`."""
    client = client or get_client()
    course_id = _course_id(course, conn)
    raw = client.get_all(
        f"/courses/{course_id}/discussion_topics", {"only_announcements": "true"}
    )
    items = [_announcement(client, course_id, a) for a in raw]
    return [i for i in items if is_recent(i, since)]


def get_assignments(
    course: int | str,
    since: datetime | str | None = None,
    *,
    client: CanvasClient | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[Item]:
    """Assignments posted, edited or due on or after `since`, or with no due date."""
    client = client or get_client()
    course_id = _course_id(course, conn)
    raw = client.get_all(
        f"/courses/{course_id}/assignments", {"include[]": "submission"}
    )
    items = [_assignment(client, course_id, a) for a in raw]
    return [i for i in items if is_recent(i, since)]


def get_announcement(course: int | str, name: str, **kwargs: Any) -> list[Item]:
    """Announcements with this name. A list, because names are not unique."""
    return _match_name(get_announcements(course, **kwargs), name)


def get_assignment(course: int | str, name: str, **kwargs: Any) -> list[Item]:
    """Assignments with this name. A list, because names are not unique."""
    return _match_name(get_assignments(course, **kwargs), name)


def get_file_info(file_id: int, client: CanvasClient | None = None) -> Item:
    """Metadata for a file linked from a post."""
    return _file((client or get_client()).get(f"/files/{file_id}"))


# --- filtering ---------------------------------------------------------------

def parse_time(value: datetime | str) -> datetime:
    """Parse a time; one without a zone is taken as local time."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(timezone.utc)


def is_recent(item: Item, since: datetime | str | None) -> bool:
    if since is None:
        return True
    if item["type"] == "assignment" and item["due_at"] is None:
        return True
    cutoff = parse_time(since)
    times = (item.get("posted_at"), item.get("updated_at"), item.get("due_at"))
    return any(parse_time(t) >= cutoff for t in times if t)


def _match_name(items: list[Item], name: str) -> list[Item]:
    """Case-insensitive exact matches, else partial matches."""
    wanted = " ".join(name.lower().split())
    if not wanted:
        return []
    named = [(" ".join(i["name"].lower().split()), i) for i in items]
    exact = [i for n, i in named if n == wanted]
    return exact or [i for n, i in named if wanted in n]


def _course_id(course: int | str, conn: sqlite3.Connection | None) -> int:
    if isinstance(course, int):
        return course
    if conn is not None:
        return db.resolve_course(conn, course)
    with closing(db.connect_sync()) as own:
        return db.resolve_course(own, course)


# --- Canvas JSON -> plain items ----------------------------------------------

def _base(client: CanvasClient, kind: str, course_id: int, raw: Item,
          name: str | None, html: str | None) -> Item:
    text, linked_files = html_to_text(html or "", client)
    return {
        "type": kind,
        "id": f"{kind}_{raw['id']}",
        "canvas_id": raw["id"],
        "course_id": course_id,
        "name": name or "(untitled)",
        "body_text": text,
        "body_html": html or "",
        "url": raw.get("html_url"),
        # Files attached directly come with full metadata. Files only linked in
        # the text are ids that need get_file_info.
        "attachments": [_file(f) for f in raw.get("attachments") or []],
        "linked_files": linked_files,
    }


def _announcement(client: CanvasClient, course_id: int, raw: Item) -> Item:
    return {
        **_base(client, "announcement", course_id, raw, raw.get("title"), raw.get("message")),
        "posted_at": raw.get("posted_at"),
        # Canvas does not report when an announcement was edited; sync.py notices
        # edits by hash and fills this in.
        "updated_at": None,
    }


def _assignment(client: CanvasClient, course_id: int, raw: Item) -> Item:
    submission = raw.get("submission") or {}
    return {
        **_base(client, "assignment", course_id, raw, raw.get("name"), raw.get("description")),
        "posted_at": raw.get("created_at"),
        "updated_at": raw.get("updated_at"),
        "due_at": raw.get("due_at"),
        "submission_state": submission.get("workflow_state"),
        "submitted_at": submission.get("submitted_at"),
        "score": submission.get("score"),
    }


def _file(raw: Item) -> Item:
    return {
        "canvas_file_id": raw["id"],
        "filename": raw.get("display_name") or raw.get("filename") or f"file {raw['id']}",
        "content_type": raw.get("content-type"),
        "size_bytes": raw.get("size"),
        "file_updated_at": raw.get("updated_at"),
        "download_url": raw.get("url") or None,  # empty when the file is locked
    }


# --- HTML --------------------------------------------------------------------

_BLOCKS = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "blockquote", "pre",
           "h1", "h2", "h3", "h4", "h5", "h6", "hr"}
_FILE_LINK = re.compile(r"/files/(\d+)(?:[/?#]|$)")


class _TextExtractor(HTMLParser):
    def __init__(self, client: CanvasClient) -> None:
        super().__init__(convert_charrefs=True)
        self.client = client
        self.parts: list[str] = []
        self.files: dict[int, None] = {}  # used as an ordered set
        self._skip = 0
        self._href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in _BLOCKS:
            self.parts.append("\n- " if tag == "li" else "\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")
        elif tag == "a":
            href = urljoin(self.client.origin + "/", (dict(attrs).get("href") or "").strip())
            file_id = _FILE_LINK.search(href) if self.client.is_canvas_url(href) else None
            if file_id:
                self.files[int(file_id.group(1))] = None
            elif href.startswith(("http://", "https://")) and not self.client.is_canvas_url(href):
                self._href = href

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag == "a" and self._href:
            # Keep outside links (Google Docs etc.) so the bot can pass them on.
            if not "".join(self.parts[-1:]).strip() == self._href:
                self.parts.append(f" ({self._href})")
            self._href = None

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str, client: CanvasClient) -> tuple[str, list[int]]:
    """Readable text, plus the ids of Canvas files the HTML links to."""
    parser = _TextExtractor(client)
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line and line != "-"), list(parser.files)
