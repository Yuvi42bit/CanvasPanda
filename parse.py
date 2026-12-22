"""Build parsed.db from sync.db, extracting the text of every PDF with PyMuPDF.

    python parse.py     run after sync.py; also refreshes brief.db

parsed.db has the same tables as sync.db, but each attachment also has its
extracted_text and each item has your bot_flags, which are never overwritten.
PDFs that were already parsed are not parsed again.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

import db
from brief import build_brief

SUBMITTED_STATES = {"submitted", "graded", "pending_review"}


class ParseError(RuntimeError):
    """The PDF is corrupt or password protected."""


@dataclass
class ParsedPDF:
    pages: list[str]

    @property
    def text(self) -> str:
        return "\n\n".join(page for page in self.pages if page)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def needs_ocr(self) -> bool:
        """True when there is no text layer at all, so it is probably a scan."""
        return not self.text


def parse_pdf(source: bytes | str | Path) -> ParsedPDF:
    """Extract text from PDF bytes or a file path."""
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ParseError("PDF is password protected")
            return ParsedPDF([page.get_text(sort=True).strip() for page in doc])
    except ParseError:
        raise
    except Exception as exc:  # PyMuPDF raises several unrelated types
        raise ParseError(f"Could not read PDF: {exc}") from exc


def run_parse(
    source: sqlite3.Connection | None = None, target: sqlite3.Connection | None = None
) -> dict[str, Any]:
    """Bring parsed.db (target) up to date with sync.db (source)."""
    if source is None:
        with closing(db.connect_sync()) as own:
            return run_parse(own, target)
    if target is None:
        with closing(db.connect_parsed()) as own:
            return run_parse(source, own)

    # Parse first, so parsed.db is only locked for the quick copy afterwards.
    attachments = [dict(r) for r in source.execute("SELECT * FROM attachments ORDER BY id")]
    log = _add_text(source, target, attachments)
    by_item: dict[str, list[dict[str, Any]]] = {}
    for row in attachments:
        del row["id"]
        by_item.setdefault(row["item_id"], []).append(row)

    with target:
        _copy_courses(source, target)
        for kind, table in db.TABLES.items():
            for item in source.execute(f"SELECT * FROM {table}").fetchall():
                _copy_item(target, kind, dict(item))
                db.save_attachments(target, item["id"], by_item.get(item["id"], []))
    return log


def _add_text(source: sqlite3.Connection, target: sqlite3.Connection,
              attachments: list[dict[str, Any]]) -> dict[str, Any]:
    """Fill in extracted_text and the final status of each attachment."""
    log: dict[str, Any] = {"parsed": [], "needs_ocr": [], "errors": [], "already_parsed_count": 0}
    done = {
        r["sha256"]: (r["status"], r["extracted_text"])
        for r in target.execute("SELECT * FROM attachments WHERE sha256 IS NOT NULL")
    }
    log["already_parsed_count"] = len(done.keys() & {a["sha256"] for a in attachments})
    for row in attachments:
        sha = row["sha256"]
        if sha is None:  # not a PDF, or never downloaded
            row["extracted_text"] = ""
            continue
        if sha not in done:
            try:
                pdf = parse_pdf(db.get_file(source, sha))
            except ParseError as exc:
                done[sha] = ("parse_error", "")
                log["errors"].append({"file": row["filename"], "error": str(exc)})
            else:
                status = "needs_ocr" if pdf.needs_ocr else "parsed"
                done[sha] = (status, pdf.text)
                log[status].append(row["filename"])
        row["status"], row["extracted_text"] = done[sha]
    return log


def _copy_courses(source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    for table in ("courses", "sync_state"):
        for row in source.execute(f"SELECT * FROM {table}"):
            db.upsert(target, table, "course_id", dict(row))
    target.execute("DELETE FROM course_aliases")
    target.executemany(
        "INSERT INTO course_aliases VALUES (?, ?)",
        [tuple(r) for r in source.execute("SELECT alias, course_id FROM course_aliases")],
    )


def _copy_item(target: sqlite3.Connection, kind: str, item: dict[str, Any]) -> None:
    submitted = item.get("submission_state") in SUBMITTED_STATES
    if submitted:
        old = target.execute(
            "SELECT submission_state FROM assignments WHERE id = ?", (item["id"],)
        ).fetchone()
        # Only on the change to submitted, so a done you later undo stays undone.
        submitted = old is None or old[0] not in SUBMITTED_STATES
    db.save_item(target, kind, item)
    if submitted:
        db.update_flags(target, item["id"], {"done": True})


if __name__ == "__main__":
    if not db.SYNC_PATH.exists():
        sys.exit("sync.db not found; run sync.py first")
    summary = run_parse()
    build_brief()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
