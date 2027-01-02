"""Build brief.db: the names and dates of everything, with no text or files.

It goes into the bot's system prompt, so the bot always knows what exists and
can look up the details with its tools.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config, db


def build_brief(
    source: sqlite3.Connection | None = None, target: sqlite3.Connection | None = None
) -> None:
    """Rebuild brief.db (target) from parsed.db (source)."""
    if source is None:
        with closing(db.connect_parsed()) as own:
            return build_brief(own, target)
    if target is None:
        with closing(db.connect_brief()) as own:
            return build_brief(source, own)

    items = db.list_items(source)
    courses = source.execute(
        "SELECT course_id, official_name FROM courses WHERE active"
    ).fetchall()
    with target:
        for table in (*db.TABLES.values(), "courses"):
            target.execute(f"DELETE FROM {table}")
        target.executemany("INSERT INTO courses VALUES (?, ?)", [tuple(c) for c in courses])
        for item in items:
            columns = ["id", "course_id", "name", "posted_at", "updated_at"]
            if item["type"] == "assignment":
                columns.append("due_at")
            db.upsert(target, db.TABLES[item["type"]], "id", {c: item[c] for c in columns})


def brief_text(conn: sqlite3.Connection, days: int | None = None) -> str:
    """brief.db as text for the system prompt.

    With `days`, leaves out what was posted, and due, longer ago than that.
    """
    since = f"{datetime.now(timezone.utc) - timedelta(days=days):%Y-%m-%dT%H:%M:%SZ}" if days else ""
    lines: list[str] = []
    for course in conn.execute("SELECT * FROM courses ORDER BY official_name").fetchall():
        lines.append(f"\n## {course['official_name']}")
        for title, table, order in (
            ("Assignments", "assignments", "due_at IS NULL, due_at"),
            ("Announcements", "announcements", "posted_at DESC"),
        ):
            lines.append(f"{title}:")
            rows = conn.execute(
                f"SELECT * FROM {table} WHERE course_id = ? ORDER BY {order}",
                (course["course_id"],),
            ).fetchall()
            old = [r for r in rows if since and max(
                r["posted_at"] or "", (r["due_at"] if table == "assignments" else "") or "") < since]
            for row in rows:
                if row in old:
                    continue
                dates = [f"posted {local_time(row['posted_at'])}"]
                if row["updated_at"] and row["updated_at"] != row["posted_at"]:
                    dates.append(f"edited {local_time(row['updated_at'])}")
                if table == "assignments":
                    dates.insert(0, f"due {local_time(row['due_at']) or 'date not set'}")
                name = " ".join(row["name"].split())
                lines.append(f"- [{row['id']}] {name} | {', '.join(dates)}")
            if old:
                lines.append(f"- {len(old)} older ones are left out; find them with search_items")
            elif not rows:
                lines.append("- none")
    return "\n".join(lines).strip() or "Nothing has been synced yet."


def now_local() -> datetime:
    zone = config.get("TIMEZONE")
    return datetime.now(ZoneInfo(zone)) if zone else datetime.now().astimezone()


def to_local(value: str) -> datetime:
    """A Canvas UTC time in the student's own time zone."""
    zone = config.get("TIMEZONE")
    return datetime.fromisoformat(value).astimezone(ZoneInfo(zone) if zone else None)


def local_time(value: str | None) -> str | None:
    """A Canvas UTC time in the student's own time zone, with the weekday."""
    if not value:
        return None
    moment = to_local(value)
    return f"{moment:%a %Y-%m-%d} {clock(moment)}"


def clock(moment: datetime) -> str:
    """12-hour time, like "3:05 PM"."""
    return f"{moment.hour % 12 or 12}:{moment:%M} {'AM' if moment.hour < 12 else 'PM'}"


if __name__ == "__main__":
    build_brief()
    with closing(db.connect_brief()) as brief:
        print(brief_text(brief))
