"""REST API for other clients. The terminal app is cli.py.

    pip install "canvaspanda[server]"
    uvicorn canvaspanda.main:app        http://127.0.0.1:8000, docs at /docs

The API has no login, so keep it on 127.0.0.1.
"""

from __future__ import annotations

import threading
import uuid
from contextlib import asynccontextmanager, closing
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import db
from .agent import Agent
from .api import CanvasError
from .brain import BrainError
from .brief import build_brief
from .provider import background_brain
from .sync import sync_all

_sync_lock = threading.Lock()
_conversations: dict[str, Agent] = {}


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
    note: str = ""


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
            _conversations[conversation_id] = Agent(background_brain())
        agent = _conversations.get(conversation_id)
        if agent is None:  # conversations are kept in memory only
            raise HTTPException(404, "Unknown conversation; it may predate a restart")
        if request.conversation_id is not None:  # a local model may have been stopped since
            agent.use_brain(background_brain())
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
