"""Sync Canvas into sync.db, downloading only files that are new or changed.

PDFs are stored as they are; parse.py turns them into text. The files of items
marked done are not looked at again.

    python -m canvaspanda.sync      runs a sync and prints the changelog as JSON
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import config, db, tools
from .api import CanvasClient, CanvasError, get_client
from .brief import build_brief
from .parse import run_parse

DEFAULT_LOOKBACK_DAYS = 60
SUBMITTED_STATES = {"submitted", "graded", "pending_review"}
FETCHERS = {
    "assignment": tools.get_assignments,
    "announcement": tools.get_announcements,
}
# Item columns whose change counts as an update -> how the changelog names it.
TRACKED = {
    "name": "name",
    "content_hash": "text",
    "due_at": "due_at",
    "submission_state": "submission",
    "submitted_at": "submission",
    "score": "score",
}
NOT_COLUMNS = {"type", "attachments", "linked_files"}


def sync_all(on_progress: Callable[[str], None] = lambda step: None) -> dict[str, Any]:
    """Canvas -> sync.db -> parsed.db -> brief.db. Returns the changelog."""
    log = run_sync(on_progress=on_progress)
    on_progress("comparing PDFs")
    log["pdfs"] = run_parse(on_progress=on_progress)
    build_brief()
    return log


def run_sync(
    conn: sqlite3.Connection | None = None,
    client: CanvasClient | None = None,
    lookback_days: int | None = None,
    on_progress: Callable[[str], None] = lambda step: None,
) -> dict[str, Any]:
    """Sync every active class and return the changelog.

    Raises CanvasError if the class list can't be fetched. Later failures are
    listed under "errors" and the rest of the sync carries on.
    """
    client = client or get_client()
    if conn is None:
        with closing(db.connect_sync()) as own:
            return run_sync(own, client, lookback_days, on_progress)
    if lookback_days is None:
        lookback_days = int(config.get("SYNC_LOOKBACK_DAYS") or DEFAULT_LOOKBACK_DAYS)

    started = datetime.now(timezone.utc)
    log: dict[str, Any] = {
        "added": [], "updated": [], "removed": [], "unchanged_count": 0, "errors": [],
    }
    on_progress("finding your classes")
    for course in sync_courses(conn, client):
        on_progress(f"checking {course['official_name']} for changes")
        _sync_course(conn, client, course, started, lookback_days, log)
    with conn:
        db.delete_unused_files(conn)
    return log


# --- class profile -----------------------------------------------------------

SHORT_NAMES = {
    "biology": "bio", "chemistry": "chem", "physics": "phys", "history": "hist",
    "calculus": "calc", "mathematics": "math", "geometry": "geo", "algebra": "alg",
    "literature": "lit", "psychology": "psych", "economics": "econ",
    "government": "gov", "statistics": "stats", "geography": "geog",
    "philosophy": "phil", "english": "eng", "spanish": "span",
    "engineering": "engr", "environmental": "enviro",
}
_FILLER = {"and", "of", "the", "to", "in", "for", "a", "an", "with", "period",
           "section", "sec", "per", "fall", "spring", "semester", "honors", "ap"}


def make_aliases(course: dict[str, Any]) -> list[str]:
    """Shorthand for a class: "AP US History" -> apush, us history, history, hist."""
    name = course["official_name"]
    aliases = {name, course.get("nickname"), course.get("course_code")}
    # Drop anything after a separator: "Biology - Period 3 - Smith".
    words = re.findall(r"[A-Za-z]+", re.split(r"\s[-–|]\s|[:(]", name)[0])
    subject = [w for w in words if w.lower() not in _FILLER]
    aliases.add(" ".join(subject))
    for word in subject:
        if len(word) > 3:
            aliases.add(word)
        aliases.add(SHORT_NAMES.get(word.lower()))
    letters = [w for w in words if w.lower() not in _FILLER - {"ap", "honors"}]
    if len(letters) > 1:
        # Short all-caps words stay whole: AP + US + H(istory).
        aliases.add("".join(w if w.isupper() and len(w) <= 3 else w[0] for w in letters))
    return sorted({a.lower() for a in aliases if a and len(a) > 1})


def sync_courses(conn: sqlite3.Connection, client: CanvasClient) -> list[dict[str, Any]]:
    courses = tools.get_courses(client)
    now = _iso(datetime.now(timezone.utc))
    with conn:
        for course in courses:
            db.save_course(conn, course, make_aliases(course), now)
        db.deactivate_other_courses(conn, [c["course_id"] for c in courses])
    return courses


# --- items -------------------------------------------------------------------

def _sync_course(conn: sqlite3.Connection, client: CanvasClient, course: dict[str, Any],
                 started: datetime, lookback_days: int, log: dict[str, Any]) -> None:
    course_id = course["course_id"]
    since = started - timedelta(days=lookback_days)
    last = db.get_last_synced(conn, course_id)
    if last:  # after a long break, reach back to the last sync
        since = min(since, tools.parse_time(last))

    complete = True
    for kind, fetch in FETCHERS.items():
        # List everything: old items we track may have been edited, and only the
        # full list shows what was removed. Bodies come with the list anyway.
        try:
            items = fetch(course_id, client=client)
        except CanvasError as exc:
            complete = False
            log["errors"].append(
                {"course": course["official_name"], "item": f"{kind}s", "error": str(exc)}
            )
            continue

        known = db.get_course_items(conn, kind, course_id)
        for item in items:
            old = known.pop(item["id"], None)
            if old is not None or tools.is_recent(item, since):
                _sync_item(conn, client, course, item, old, log)

        for old in known.values():
            if old["removed_at"] is None:
                with conn:
                    db.mark_removed(conn, kind, old["id"], _iso(started))
                log["removed"].append(_entry(course, kind, old))

    if complete:
        with conn:
            db.set_last_synced(conn, course_id, _iso(started))


def _sync_item(conn: sqlite3.Connection, client: CanvasClient, course: dict[str, Any],
               item: dict[str, Any], old: sqlite3.Row | None, log: dict[str, Any]) -> None:
    kind = item["type"]
    row = {k: v for k, v in item.items() if k not in NOT_COLUMNS}
    row["content_hash"] = _sha256(item["body_text"].encode())
    row["removed_at"] = None

    changes: list[str] = []
    if old is not None:
        changes = [label for col, label in TRACKED.items() if col in row and row[col] != old[col]]
        if old["removed_at"]:
            changes.append("restored")
    if kind == "announcement":
        if old is None:
            row["updated_at"] = row["posted_at"]
        elif "name" in changes or "text" in changes:
            row["updated_at"] = _iso(datetime.now(timezone.utc))
        else:
            row["updated_at"] = old["updated_at"]

    # Downloads happen before the write transaction opens. Work that is already
    # done keeps the files it has: no checking, downloading or parsing.
    old_files = db.get_attachments(conn, item["id"])
    if old is not None and (db.get_flags(conn, item["id"]) or {}).get("done"):
        files, errors = [_columns(f) for f in old_files.values()], []
    else:
        files, errors = _sync_files(conn, client, item, old_files)
    log["errors"] += [
        {"course": course["official_name"], "item": item["name"], "error": e} for e in errors
    ]
    if old is not None and _file_versions(old_files.values()) != _file_versions(files):
        changes.append("attachments")

    # Only on the change to submitted, so a done you later undo stays undone.
    newly_submitted = row.get("submission_state") in SUBMITTED_STATES and (
        old is None or old["submission_state"] not in SUBMITTED_STATES
    )
    with conn:
        db.save_item(conn, kind, row)
        db.save_attachments(conn, item["id"], files)
        db.add_bot_entry(conn, kind, item["id"], course["official_name"], item["name"])
        if newly_submitted:
            db.update_flags(conn, item["id"], {"done": True})

    if old is None:
        log["added"].append(_entry(course, kind, item))
    elif changes:
        log["updated"].append(
            {**_entry(course, kind, item), "changes": list(dict.fromkeys(changes))}
        )
    else:
        log["unchanged_count"] += 1


# --- attachments -------------------------------------------------------------

def _sync_files(
    conn: sqlite3.Connection, client: CanvasClient, item: dict[str, Any],
    old_files: dict[int, sqlite3.Row],
) -> tuple[list[dict[str, Any]], list[str]]:
    """The attachment rows an item should now have, plus any errors."""
    infos = {f["canvas_file_id"]: f for f in item["attachments"]}
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for file_id in dict.fromkeys([*infos, *item["linked_files"]]):
        info = infos.get(file_id)
        try:
            # A teacher can replace a file without touching the post, so linked
            # files are checked every time. This fetches metadata, not the file.
            info = info or tools.get_file_info(file_id, client)
            rows.append(_load_file(conn, client, info))
        except CanvasError as exc:
            name = info["filename"] if info else f"file {file_id}"
            errors.append(f"{name}: {exc}")
            if file_id in old_files:  # keep the last good copy, retry next sync
                rows.append(_columns(old_files[file_id]))
            else:
                rows.append({
                    "canvas_file_id": file_id, "filename": name, "content_type": None,
                    "size_bytes": None, "file_updated_at": None, "sha256": None,
                    "status": "unavailable",
                })
    return rows, errors


def _load_file(conn: sqlite3.Connection, client: CanvasClient,
               info: dict[str, Any]) -> dict[str, Any]:
    row = {k: v for k, v in info.items() if k != "download_url"}
    is_pdf = (info["content_type"] == "application/pdf"
              or info["filename"].lower().endswith(".pdf"))
    if not is_pdf:
        return {**row, "sha256": None, "status": "unsupported"}

    same = db.find_file_version(
        conn, info["canvas_file_id"], info["file_updated_at"], info["size_bytes"]
    )
    if same is None:
        if not info["download_url"]:
            raise CanvasError("file is locked")
        data = client.download(info["download_url"])
        digest = _sha256(data)
        with conn:
            db.save_file(conn, digest, data)
        return {**row, "sha256": digest, "status": "downloaded"}
    return {**row, "sha256": same["sha256"], "status": same["status"]}


# --- helpers -----------------------------------------------------------------

def _columns(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys() if k not in ("id", "item_id")}


def _file_versions(rows: Any) -> set[tuple]:
    """What makes an attachment different. Non-PDFs aren't hashed, so use the date."""
    return {
        (r["canvas_file_id"], r["filename"], r["status"], r["sha256"] or r["file_updated_at"])
        for r in rows
    }


def _entry(course: dict[str, Any], kind: str, item: Any) -> dict[str, Any]:
    return {"id": item["id"], "type": kind, "course": course["official_name"],
            "name": item["name"]}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    try:
        print(json.dumps(sync_all(), indent=2, ensure_ascii=False))
    except CanvasError as exc:
        sys.exit(f"Sync failed: {exc}")
