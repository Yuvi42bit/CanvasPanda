"""The calendar: to-dos, reminders and events, in sqlbot.db.

Days and times are the student's own, as "2027-01-04" and "16:00". Canvas due dates
aren't copied here; they are looked up, so they are always current.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from . import db
from .brief import clock, now_local, to_local

KINDS = ("todo", "reminder", "event")
MAX_TITLE = 200
LEFT_OVER_DAYS = 7
MAX_DAYS = 31


def _day(value: Any) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValueError(f"date must look like 2027-01-31, not {value!r}") from None


def _time(value: Any) -> str | None:
    if value in (None, ""):
        return None
    for form in ("%H:%M", "%I:%M %p", "%I %p", "%I:%M%p", "%I%p"):
        try:
            return datetime.strptime(str(value).strip().upper(), form).strftime("%H:%M")
        except ValueError:
            continue
    raise ValueError(f"time must look like 16:00 or 4:00 PM, not {value!r}")


def _title(value: Any) -> str:
    title = " ".join(str(value or "").split())
    if not title or len(title) > MAX_TITLE:
        raise ValueError(f"title must be 1 to {MAX_TITLE} characters")
    return title


def _kind(value: Any) -> str:
    if value not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return value


def _done(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("done must be true or false")
    return value


def add(conn: sqlite3.Connection, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add entries, all or none. One that is already there isn't added twice."""
    if not entries:
        raise ValueError("No entries were given")
    rows = [(_kind(e.get("kind", "todo")), _title(e.get("title")), _day(e.get("date")),
             _time(e.get("time"))) for e in entries]
    added = []
    with conn:
        for row in rows:
            same = conn.execute(
                "SELECT * FROM bot.calendar WHERE kind = ? AND title = ? AND day = ? AND time IS ?",
                row).fetchone()
            added.append(same or conn.execute(
                "INSERT INTO bot.calendar (kind, title, day, time) VALUES (?, ?, ?, ?) RETURNING *",
                row).fetchone())
    return [_entry(r) for r in added]


def change(conn: sqlite3.Connection, entry_id: int, changes: dict[str, Any]) -> dict[str, Any]:
    """Change only what is given: title, date, time ("" for none), kind or done."""
    checks = {"title": ("title", _title), "date": ("day", _day), "time": ("time", _time),
              "kind": ("kind", _kind), "done": ("done", _done)}
    if unknown := changes.keys() - checks:
        raise ValueError(f"Can't change {', '.join(sorted(unknown))}")
    values = {checks[k][0]: checks[k][1](v) for k, v in changes.items()}
    if not values:
        raise ValueError("Nothing to change was given")
    if {"day", "time"} & values.keys():
        values["reminded"] = False
    with conn:
        row = conn.execute(
            f"UPDATE bot.calendar SET {', '.join(f'{c} = :{c}' for c in values)} "
            "WHERE id = :id RETURNING *", {**values, "id": entry_id}).fetchone()
    if row is None:
        raise LookupError(f"There is no calendar entry {entry_id}")
    return _entry(row)


def delete(conn: sqlite3.Connection, entry_id: int) -> dict[str, Any]:
    with conn:
        row = conn.execute("DELETE FROM bot.calendar WHERE id = ? RETURNING *", (entry_id,)).fetchone()
    if row is None:
        raise LookupError(f"There is no calendar entry {entry_id}")
    return _entry(row)


def _entry(row: sqlite3.Row) -> dict[str, Any]:
    return {"id": row["id"], "kind": row["kind"], "title": row["title"],
            "date": f"{date.fromisoformat(row['day']):%a %Y-%m-%d}",
            "time": clock(datetime.strptime(row["time"], "%H:%M")) if row["time"] else None,
            "done": bool(row["done"])}


def view(conn: sqlite3.Connection, start: date, days: int) -> dict[str, Any]:
    """Each day's entries and Canvas due dates, and what is left over from before today."""
    days = max(1, min(int(days), MAX_DAYS))
    due: dict[date, list[dict[str, Any]]] = {}
    for item in db.list_items(conn, "assignment"):
        if item["due_at"]:
            when = to_local(item["due_at"])
            due.setdefault(when.date(), []).append(
                {"id": item["id"], "name": item["name"], "course": item["course"],
                 "due": clock(when), "done": item["bot_flags"]["done"]})
    out = []
    for day in (start + timedelta(days=n) for n in range(days)):
        rows = conn.execute("SELECT * FROM bot.calendar WHERE day = ? ORDER BY time IS NULL, time, id",
                            (day.isoformat(),))
        out.append({"date": f"{day:%a %Y-%m-%d}", "entries": [_entry(r) for r in rows],
                    "due_on_canvas": due.get(day, [])})
    today = now_local().date()
    left = conn.execute(
        """SELECT * FROM bot.calendar WHERE day < ? AND day >= ? AND NOT done AND kind != 'event'
           ORDER BY day, time""",
        (today.isoformat(), (today - timedelta(days=LEFT_OVER_DAYS)).isoformat()))
    return {"days": out, "left_over": [_entry(r) for r in left]}


def take_due_reminders(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Reminders whose time has come, also while the app was closed. Each only once."""
    now = now_local()
    since = (now.date() - timedelta(days=LEFT_OVER_DAYS)).isoformat()
    with conn:
        rows = conn.execute(
            """UPDATE bot.calendar SET reminded = 1
               WHERE kind = 'reminder' AND NOT done AND NOT reminded AND day >= ?
                 AND (day < ? OR (day = ? AND (time IS NULL OR time <= ?)))
               RETURNING *""",
            (since, now.date().isoformat(), now.date().isoformat(), f"{now:%H:%M}")).fetchall()
    return [_entry(r) for r in rows]
