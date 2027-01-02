"""SQLite schemas and queries for the four databases.

sync.db    written by sync.py: what Canvas has, plus the raw PDF files
parsed.db  written by parse.py: the same tables, plus the text of each PDF.
           This is the one the bot's tools read.
brief.db   written by brief.py: only names and dates, for the bot's system prompt
sqlbot.db  the bot's own notebook: done, priority, tags and a note for every
           assignment and announcement, and what it has learned about each
           class (see profiles.py), and the calendar (see planner.py). Nothing from Canvas can replace these.

sqlbot.db is attached to sync.db and parsed.db connections under the name "bot".

Item ids look like "assignment_123" / "announcement_456" (type + Canvas id), so
one id identifies an item across both tables.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .config import DATA_DIR

TABLES = {"assignment": "assignments", "announcement": "announcements"}
FLAG_NAMES = ("done", "priority", "tags", "note")

# Shared by both databases. $TEXT is a column only parsed.db has.
_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS courses (
    course_id     INTEGER PRIMARY KEY,
    official_name TEXT NOT NULL,
    course_code   TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
-- One alias may fit several classes; resolve_course reports that as ambiguous.
CREATE TABLE IF NOT EXISTS course_aliases (
    alias     TEXT NOT NULL,
    course_id INTEGER NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    PRIMARY KEY (alias, course_id)
);
CREATE TABLE IF NOT EXISTS assignments (
    id               TEXT PRIMARY KEY,
    canvas_id        INTEGER NOT NULL,
    course_id        INTEGER NOT NULL REFERENCES courses(course_id),
    name             TEXT NOT NULL,
    body_text        TEXT NOT NULL,
    body_html        TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    posted_at        TEXT,
    updated_at       TEXT,
    due_at           TEXT,
    submission_state TEXT,
    submitted_at     TEXT,
    score            REAL,
    url              TEXT,
    removed_at       TEXT,
    UNIQUE (course_id, canvas_id)
);
CREATE TABLE IF NOT EXISTS announcements (
    id           TEXT PRIMARY KEY,
    canvas_id    INTEGER NOT NULL,
    course_id    INTEGER NOT NULL REFERENCES courses(course_id),
    name         TEXT NOT NULL,
    body_text    TEXT NOT NULL,
    body_html    TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    posted_at    TEXT,
    updated_at   TEXT,
    url          TEXT,
    removed_at   TEXT,
    UNIQUE (course_id, canvas_id)
);
-- status in sync.db:   downloaded
-- status in parsed.db: parsed | needs_ocr | parse_error
-- status in both:      unsupported (not a PDF)
--                      unavailable (locked or not downloadable; retried every sync)
CREATE TABLE IF NOT EXISTS attachments (
    id              INTEGER PRIMARY KEY,
    item_id         TEXT NOT NULL,
    canvas_file_id  INTEGER NOT NULL,
    filename        TEXT NOT NULL,
    content_type    TEXT,
    size_bytes      INTEGER,
    file_updated_at TEXT,
    sha256          TEXT,
    status          TEXT NOT NULL,
    $TEXT
    UNIQUE (item_id, canvas_file_id)
);
CREATE TABLE IF NOT EXISTS sync_state (
    course_id      INTEGER PRIMARY KEY REFERENCES courses(course_id),
    last_synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assignments_due ON assignments(due_at);
CREATE INDEX IF NOT EXISTS idx_announcements_posted ON announcements(posted_at);
CREATE INDEX IF NOT EXISTS idx_attachments_file ON attachments(canvas_file_id);
CREATE INDEX IF NOT EXISTS idx_attachments_sha ON attachments(sha256);
"""
SYNC_SCHEMA = _TABLES_SQL.replace("$TEXT", "") + """
-- PDF contents, stored once however many posts share the file.
CREATE TABLE IF NOT EXISTS files (
    sha256  TEXT PRIMARY KEY,
    content BLOB NOT NULL
);
"""
PARSED_SCHEMA = _TABLES_SQL.replace("$TEXT", "extracted_text TEXT NOT NULL DEFAULT '',")
BOT_SCHEMA = "".join(
    f"""
CREATE TABLE IF NOT EXISTS bot.{table} (
    id         TEXT PRIMARY KEY,
    class      TEXT NOT NULL,
    name       TEXT NOT NULL,
    done       INTEGER NOT NULL DEFAULT 0,
    priority   TEXT,
    tags       TEXT NOT NULL DEFAULT '[]',
    note       TEXT NOT NULL DEFAULT '',
    updated_at TEXT
);
"""
    for table in TABLES.values()
) + """
-- source: student (said in the chat) | posts (learned; post_ids is the evidence)
CREATE TABLE IF NOT EXISTS bot.class_facts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id  INTEGER NOT NULL,
    fact       TEXT NOT NULL,
    source     TEXT NOT NULL,
    post_ids   TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
-- Posts already used for learning. version changes when a post is edited.
CREATE TABLE IF NOT EXISTS bot.studied_posts (
    item_id TEXT PRIMARY KEY,
    version TEXT NOT NULL
);
-- See planner.py. day is 2027-01-31 and time 16:00, in the student's time zone.
CREATE TABLE IF NOT EXISTS bot.calendar (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    kind     TEXT NOT NULL,
    title    TEXT NOT NULL,
    day      TEXT NOT NULL,
    time     TEXT,
    done     INTEGER NOT NULL DEFAULT 0,
    reminded INTEGER NOT NULL DEFAULT 0
);
"""
BRIEF_SCHEMA = """
CREATE TABLE IF NOT EXISTS courses (
    course_id     INTEGER PRIMARY KEY,
    official_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assignments (
    id         TEXT PRIMARY KEY,
    course_id  INTEGER NOT NULL REFERENCES courses(course_id),
    name       TEXT NOT NULL,
    posted_at  TEXT,
    updated_at TEXT,
    due_at     TEXT
);
CREATE TABLE IF NOT EXISTS announcements (
    id         TEXT PRIMARY KEY,
    course_id  INTEGER NOT NULL REFERENCES courses(course_id),
    name       TEXT NOT NULL,
    posted_at  TEXT,
    updated_at TEXT
);
"""


class CourseLookupError(LookupError):
    """A class name matched no course, or more than one."""


def connect_sync() -> sqlite3.Connection:
    """Open sync.db, creating it if needed."""
    return _connect("sync.db", SYNC_SCHEMA, with_bot=True)


def connect_parsed() -> sqlite3.Connection:
    """Open parsed.db, creating it if needed."""
    return _connect("parsed.db", PARSED_SCHEMA, with_bot=True)


def connect_brief() -> sqlite3.Connection:
    """Open brief.db, creating it if needed."""
    return _connect("brief.db", BRIEF_SCHEMA)


def _connect(name: str, schema: str, with_bot: bool = False) -> sqlite3.Connection:
    DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / name, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(schema)
    if with_bot:
        conn.execute("ATTACH ? AS bot", (str(DATA_DIR / "sqlbot.db"),))
        conn.executescript(BOT_SCHEMA)
    return conn


def upsert(conn: sqlite3.Connection, table: str, key: str, row: dict[str, Any]) -> None:
    """Insert, or update only the given columns. Names come from code, not input."""
    cols = list(row)
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join(':' + c for c in cols)}) "
        f"ON CONFLICT ({key}) DO UPDATE SET {updates}",
        row,
    )


# --- courses -----------------------------------------------------------------

def save_course(
    conn: sqlite3.Connection, course: dict[str, Any], aliases: list[str], now: str
) -> None:
    """Save a class. Aliases are only generated once, so your edits stick."""
    is_new = conn.execute(
        "SELECT 1 FROM courses WHERE course_id = ?", (course["course_id"],)
    ).fetchone() is None
    conn.execute(
        """INSERT INTO courses
               (course_id, official_name, course_code, created_at, updated_at)
           VALUES (:course_id, :official_name, :course_code, :now, :now)
           ON CONFLICT (course_id) DO UPDATE SET
               official_name = excluded.official_name,
               course_code = excluded.course_code,
               active = 1,
               updated_at = excluded.updated_at""",
        {**course, "now": now},
    )
    if is_new:
        for alias in aliases:
            add_alias(conn, course["course_id"], alias)


def deactivate_other_courses(conn: sqlite3.Connection, active_ids: list[int]) -> None:
    marks = ",".join("?" * len(active_ids))
    conn.execute(
        f"UPDATE courses SET active = 0 WHERE course_id NOT IN ({marks})", active_ids
    )


def _normalize(name: str) -> str:
    return " ".join(name.lower().split())


def add_alias(conn: sqlite3.Connection, course_id: int, alias: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO course_aliases VALUES (?, ?)",
        (_normalize(alias), course_id),
    )


def resolve_course(conn: sqlite3.Connection, course: int | str) -> int:
    """Turn a course id, alias or part of a class name into a course id."""
    text = _normalize(str(course))
    if text.isdigit():
        return int(text)
    rows = conn.execute(
        """SELECT c.course_id, c.official_name FROM courses c
           JOIN course_aliases a USING (course_id)
           WHERE c.active AND a.alias = ?""",
        (text,),
    ).fetchall()
    if not rows and text:
        rows = conn.execute(
            """SELECT course_id, official_name FROM courses
               WHERE active AND instr(lower(official_name), ?) > 0""",
            (text,),
        ).fetchall()
    if len(rows) == 1:
        return rows[0]["course_id"]
    if not rows:
        raise CourseLookupError(f"No class matches {course!r}")
    names = ", ".join(r["official_name"] for r in rows)
    raise CourseLookupError(f"{course!r} matches several classes: {names}")


def get_last_synced(conn: sqlite3.Connection, course_id: int) -> str | None:
    row = conn.execute(
        "SELECT last_synced_at FROM sync_state WHERE course_id = ?", (course_id,)
    ).fetchone()
    return row[0] if row else None


def set_last_synced(conn: sqlite3.Connection, course_id: int, now: str) -> None:
    upsert(conn, "sync_state", "course_id",
           {"course_id": course_id, "last_synced_at": now})


# --- items -------------------------------------------------------------------

def get_course_items(
    conn: sqlite3.Connection, kind: str, course_id: int
) -> dict[str, sqlite3.Row]:
    rows = conn.execute(f"SELECT * FROM {TABLES[kind]} WHERE course_id = ?", (course_id,))
    return {row["id"]: row for row in rows}


def save_item(conn: sqlite3.Connection, kind: str, row: dict[str, Any]) -> None:
    """Write what Canvas says about an item. Flags and notes are not touched."""
    upsert(conn, TABLES[kind], "id", row)


def mark_removed(conn: sqlite3.Connection, kind: str, item_id: str, now: str) -> None:
    conn.execute(f"UPDATE {TABLES[kind]} SET removed_at = ? WHERE id = ?", (now, item_id))


def add_bot_entry(
    conn: sqlite3.Connection, kind: str, item_id: str, course: str, name: str
) -> None:
    """Give an item its row in sqlbot.db, or refresh the name of the one it has."""
    conn.execute(
        f"""INSERT INTO bot.{TABLES[kind]} (id, class, name) VALUES (?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET class = excluded.class, name = excluded.name""",
        (item_id, course, name),
    )


def get_flags(conn: sqlite3.Connection, item_id: str) -> dict[str, Any] | None:
    """An item's done, priority, tags and note, or None if there is no such item."""
    table = TABLES.get(item_id.split("_")[0])
    row = table and conn.execute(
        f"SELECT * FROM bot.{table} WHERE id = ?", (item_id,)
    ).fetchone()
    return _flags(row) if row else None


def _flags(row: sqlite3.Row) -> dict[str, Any]:
    return {"done": bool(row["done"]), "priority": row["priority"],
            "tags": json.loads(row["tags"]), "note": row["note"]}


def update_flags(
    conn: sqlite3.Connection, item_id: str, changes: dict[str, Any]
) -> dict[str, Any] | None:
    """Set the given flags, keep the rest. Returns all flags, or None if no such item."""
    unknown = set(changes) - set(FLAG_NAMES)
    if unknown:
        raise ValueError(f"Unknown flags: {', '.join(sorted(unknown))}")
    if changes and get_flags(conn, item_id) is not None:
        values = {**changes, "now": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if "tags" in values:
            values["tags"] = json.dumps(values["tags"], ensure_ascii=False)
        conn.execute(
            f"""UPDATE bot.{TABLES[item_id.split("_")[0]]}
                SET {", ".join(f"{name} = :{name}" for name in changes)}, updated_at = :now
                WHERE id = :id""",
            {**values, "id": item_id},
        )
    return get_flags(conn, item_id)


def list_items(
    conn: sqlite3.Connection, kind: str | None = None, course_id: int | None = None
) -> list[dict[str, Any]]:
    """Items in parsed.db with their class, flags and attachments.

    Leaves out items removed from Canvas and classes that are no longer active.
    """
    files: dict[str, list[dict[str, Any]]] = {}
    for f in conn.execute(
        "SELECT item_id, filename, status, extracted_text FROM attachments ORDER BY id"
    ):
        files.setdefault(f["item_id"], []).append(
            {"filename": f["filename"], "status": f["status"], "text": f["extracted_text"]}
        )
    items = []
    for name in [kind] if kind else TABLES:
        rows = conn.execute(
            f"""SELECT i.*, c.official_name AS course,
                       b.done, b.priority, b.tags, b.note
                FROM main.{TABLES[name]} i
                JOIN courses c USING (course_id)
                JOIN bot.{TABLES[name]} b ON b.id = i.id
                WHERE i.removed_at IS NULL AND c.active
                  AND (:course IS NULL OR i.course_id = :course)""",
            {"course": course_id},
        )
        for row in rows:
            item = {"type": name, **dict(row)}
            for column in ("body_html", "content_hash", "removed_at", *FLAG_NAMES):
                del item[column]
            item["bot_flags"] = _flags(row)
            item["attachments"] = files.get(item["id"], [])
            items.append(item)
    return items


# --- attachments -------------------------------------------------------------

def get_attachments(conn: sqlite3.Connection, item_id: str) -> dict[int, sqlite3.Row]:
    rows = conn.execute("SELECT * FROM attachments WHERE item_id = ?", (item_id,))
    return {row["canvas_file_id"]: row for row in rows}


def find_file_version(
    conn: sqlite3.Connection, file_id: int, updated_at: str | None, size: int | None
) -> sqlite3.Row | None:
    """This exact version of a file, if any item already has it."""
    return conn.execute(
        """SELECT * FROM attachments
           WHERE canvas_file_id = ? AND file_updated_at = ? AND size_bytes IS ?
             AND status != 'unavailable' LIMIT 1""",
        (file_id, updated_at, size),
    ).fetchone()


def save_file(conn: sqlite3.Connection, sha256: str, content: bytes) -> None:
    conn.execute("INSERT OR IGNORE INTO files VALUES (?, ?)", (sha256, content))


def get_file(conn: sqlite3.Connection, sha256: str) -> bytes:
    return conn.execute(
        "SELECT content FROM files WHERE sha256 = ?", (sha256,)
    ).fetchone()[0]


def delete_unused_files(conn: sqlite3.Connection) -> None:
    conn.execute(
        """DELETE FROM files WHERE sha256 NOT IN
           (SELECT sha256 FROM attachments WHERE sha256 IS NOT NULL)"""
    )


def save_attachments(
    conn: sqlite3.Connection, item_id: str, rows: list[dict[str, Any]]
) -> None:
    """Make an item's attachments exactly `rows`."""
    keep = [row["canvas_file_id"] for row in rows]
    conn.execute(
        f"""DELETE FROM attachments WHERE item_id = ?
            AND canvas_file_id NOT IN ({','.join('?' * len(keep))})""",
        (item_id, *keep),
    )
    for row in rows:
        upsert(conn, "attachments", "item_id, canvas_file_id",
               {**row, "item_id": item_id})
