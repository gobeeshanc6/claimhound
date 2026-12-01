"""Dispatches: a handler asks the agent service to work the queue with several claim agents at once."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import Connection, func, select

from claimhound.backend import db
from claimhound.backend.service import NotFound, Rejected


class DispatchIn(BaseModel):
    requested_by: str = Field(min_length=2)
    max_agents: int = Field(default=10, ge=1, le=25)


class DispatchFinish(BaseModel):
    summary: dict[str, Any]


class Dispatch(BaseModel):
    id: str
    requested_by: str
    max_agents: int
    claims: int
    status: str
    summary: dict[str, Any] | None
    started_at: datetime | None
    finished_at: datetime | None


def start(conn: Connection, request: DispatchIn) -> Dispatch:
    if conn.execute(select(db.dispatches.c.id).where(db.dispatches.c.status == "running")).first():
        raise Rejected("A dispatch is already working the queue.")
    waiting = conn.execute(
        select(func.count())
        .select_from(db.claims)
        .where(db.claims.c.set_name == "queue", db.claims.c.status == "received")
    ).scalar_one()
    if waiting == 0:
        raise Rejected("No claims are waiting to be assessed.")
    dispatch_id = f"DSP-{uuid.uuid4().hex[:8]}"
    conn.execute(
        db.dispatches.insert().values(
            id=dispatch_id,
            requested_by=request.requested_by,
            max_agents=request.max_agents,
            claims=waiting,
            status="running",
        )
    )
    return get(conn, dispatch_id)


def finish(conn: Connection, dispatch_id: str, body: DispatchFinish) -> Dispatch:
    get(conn, dispatch_id)
    conn.execute(
        db.dispatches.update()
        .where(db.dispatches.c.id == dispatch_id)
        .values(status="finished", summary=body.summary, finished_at=datetime.now(UTC))
    )
    return get(conn, dispatch_id)


def abandon(conn: Connection, dispatch_id: str, reason: str) -> None:
    conn.execute(
        db.dispatches.update()
        .where(db.dispatches.c.id == dispatch_id)
        .values(status="finished", summary={"error": reason}, finished_at=datetime.now(UTC))
    )


def get(conn: Connection, dispatch_id: str) -> Dispatch:
    row = conn.execute(select(db.dispatches).where(db.dispatches.c.id == dispatch_id)).first()
    if row is None:
        raise NotFound(f"No dispatch {dispatch_id}")
    return Dispatch(**row._asdict())


def recent(conn: Connection, limit: int = 5) -> list[Dispatch]:
    rows = conn.execute(
        select(db.dispatches).order_by(db.dispatches.c.started_at.desc()).limit(limit)
    ).all()
    return [Dispatch(**row._asdict()) for row in rows]
