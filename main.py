"""CanvasPanda entry point.

    python main.py          chat in the terminal
    uvicorn main:app        run the REST API on http://127.0.0.1:8000 (docs at /docs)

The API has no login, so keep it on 127.0.0.1.
"""

from __future__ import annotations

import sys
import threading
import uuid
from contextlib import asynccontextmanager, closing
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import db
from agent import Agent
from api import CanvasError
from brain import BrainError
from brief import build_brief
from parse import run_parse
from sync import run_sync

_sync_lock = threading.Lock()
_conversations: dict[str, Agent] = {}


def sync_all() -> dict[str, Any]:
    """Canvas -> sync.db -> parsed.db -> brief.db. Returns the sync changelog."""
    log = run_sync()
    log["pdfs"] = run_parse()
    build_brief()
    return log


# --- REST API ----------------------------------------------------------------

@asynccontextmanager
async def _lifespan(_: FastAPI):
    build_brief()
    yield


app = FastAPI(title="CanvasPanda", lifespan=_lifespan)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    conversation_id: str | None = None  # leave out to start a new conversation


class FlagChanges(BaseModel):
    """Only the fields you send are changed."""

    model_config = ConfigDict(extra="forbid")
    done: bool = False
    priority: Literal["high", "medium", "low"] | None = None
    tags: list[str] = []
    notes: str = ""


@app.post("/sync")
def post_sync() -> dict[str, Any]:
    if not _sync_lock.acquire(blocking=False):
        raise HTTPException(409, "A sync is already running")
    try:
        return sync_all()
    except CanvasError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        _sync_lock.release()


@app.get("/items")
def get_items(
    type: Literal["assignment", "announcement"] | None = None,
    course: str | None = None,
    done: bool | None = None,
) -> list[dict[str, Any]]:
    with closing(db.connect_parsed()) as conn:
        try:
            course_id = db.resolve_course(conn, course) if course else None
        except db.CourseLookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        items = db.list_items(conn, type, course_id)
    return [i for i in items if done is None or i["bot_flags"]["done"] == done]


@app.patch("/items/{item_id}/flags")
def patch_flags(item_id: str, changes: FlagChanges) -> dict[str, Any]:
    with closing(db.connect_parsed()) as conn, conn:
        flags = db.update_flags(conn, item_id, changes.model_dump(exclude_unset=True))
    if flags is None:
        raise HTTPException(404, "No such item")
    return flags


@app.post("/chat")
def post_chat(request: ChatRequest) -> dict[str, Any]:
    conversation_id = request.conversation_id or uuid.uuid4().hex
    try:
        if request.conversation_id is None:
            _conversations[conversation_id] = Agent()
        agent = _conversations.get(conversation_id)
        if agent is None:  # conversations are kept in memory only
            raise HTTPException(404, "Unknown conversation; it may predate a restart")
        return {"conversation_id": conversation_id, **agent.chat(request.message)}
    except BrainError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/status")
def get_status() -> dict[str, Any]:
    with closing(db.connect_parsed()) as conn:
        def one(sql: str) -> Any:
            return conn.execute(sql).fetchone()[0]

        return {
            "syncing": _sync_lock.locked(),
            "last_synced_at": one("SELECT max(last_synced_at) FROM sync_state"),
            "classes": one("SELECT count(*) FROM courses WHERE active"),
            "assignments": len(db.list_items(conn, "assignment")),
            "announcements": len(db.list_items(conn, "announcement")),
        }


# --- terminal chat -----------------------------------------------------------

def _terminal() -> int:
    build_brief()
    try:
        agent = Agent()
    except BrainError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print("CanvasPanda. Commands: /sync /reset /quit")
    if not get_status()["last_synced_at"]:
        print("Nothing is saved yet. Type /sync to fetch your classes.")
    while True:
        try:
            line = input("you> ").strip()
            if line in ("/quit", "/exit"):
                return 0
            if line == "/reset":
                agent.reset()
                print("(conversation cleared)")
            elif line == "/sync":
                print("Syncing...")
                _print_sync(sync_all())
            elif line:
                result = agent.chat(line)
                if result["tools_used"]:
                    print(f"  [{', '.join(result['tools_used'])}]")
                print(f"panda> {result['reply']}")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        except (BrainError, CanvasError) as exc:
            print(f"Error: {exc}", file=sys.stderr)


def _print_sync(log: dict[str, Any]) -> None:
    for word in ("added", "updated", "removed"):
        for entry in log[word]:
            print(f"  {word}: {entry['name']} ({entry['course']})")
    print(f"  {log['unchanged_count']} unchanged, {len(log['pdfs']['parsed'])} PDFs parsed")
    for error in log["errors"]:
        print(f"  problem: {error['item']} ({error['course']}): {error['error']}")
    for error in log["pdfs"]["errors"]:
        print(f"  problem: {error['file']}: {error['error']}")


if __name__ == "__main__":
    sys.exit(_terminal())
