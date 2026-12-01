"""Versions of the claim agent's configuration, and the improvement rounds that propose new ones.

A round: the improver proposes a version; a senior handler approves or rejects it; an approved version
is evaluated on the held-out set; code keeps it (it becomes current) or rolls it back.
"""

from __future__ import annotations

import difflib
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import Connection, func, select

from claimhound.backend import db
from claimhound.backend.service import NotFound, Rejected


class AgentConfig(BaseModel):
    version: int
    instructions: str
    model: str
    status: str
    reason: str
    proposed_by: str
    approved_by: str | None
    verdict: dict[str, Any] | None
    created_at: datetime | None
    diff: str = ""  # against the version that was current when it was proposed
    held_out: list[dict[str, Any]] = []  # its held-out evaluation runs' measures


class ProposalIn(BaseModel):
    instructions: str = Field(min_length=200)
    model: str
    reason: str = Field(min_length=20)


class ReviewIn(BaseModel):
    approve: bool
    note: str = ""


class SettleIn(BaseModel):
    keep: bool
    verdict: dict[str, Any]
    cost_usd: str


class Round(BaseModel):
    id: str
    status: str
    started_by: str
    version: int | None
    thread_id: str | None
    notes: list[str]
    outcome: str | None
    verdict: dict[str, Any] | None
    cost_usd: str | None
    started_at: datetime | None
    finished_at: datetime | None
    proposal: AgentConfig | None = None


def current(conn: Connection) -> AgentConfig:
    row = conn.execute(
        select(db.agent_configs).where(db.agent_configs.c.status == "current")
    ).first()
    if row is None:
        raise NotFound("No current agent configuration")
    return _config(conn, row)


def version(conn: Connection, number: int) -> AgentConfig:
    row = conn.execute(select(db.agent_configs).where(db.agent_configs.c.version == number)).first()
    if row is None:
        raise NotFound(f"No configuration version {number}")
    config = _config(conn, row)
    base = current(conn)
    if base.version != number:
        config.diff = "".join(
            difflib.unified_diff(
                base.instructions.splitlines(keepends=True),
                config.instructions.splitlines(keepends=True),
                fromfile=f"version {base.version} ({base.model})",
                tofile=f"version {number} ({config.model})",
            )
        )
    return config


def versions(conn: Connection) -> list[AgentConfig]:
    rows = conn.execute(select(db.agent_configs).order_by(db.agent_configs.c.version.desc())).all()
    return [_config(conn, row) for row in rows]


def start_round(conn: Connection, started_by: str) -> Round:
    open_round = conn.execute(
        select(db.improvement_rounds.c.id).where(db.improvement_rounds.c.status != "finished")
    ).first()
    if open_round:
        raise Rejected(f"Improvement round {open_round.id} is still open.")
    round_id = f"IMP-{uuid.uuid4().hex[:6]}"
    conn.execute(
        db.improvement_rounds.insert().values(
            id=round_id, status="running", started_by=started_by, notes=[]
        )
    )
    return get_round(conn, round_id)


def attach_thread(conn: Connection, round_id: str, thread_id: str) -> None:
    _update_round(conn, round_id, thread_id=thread_id)


def propose(conn: Connection, round_id: str, proposal: ProposalIn) -> AgentConfig:
    round_ = get_round(conn, round_id)
    if round_.status != "running":
        raise Rejected(f"Round {round_id} is not waiting for a proposal ({round_.status}).")
    number = (conn.execute(select(func.max(db.agent_configs.c.version))).scalar_one() or 0) + 1
    conn.execute(
        db.agent_configs.insert().values(
            version=number,
            instructions=proposal.instructions,
            model=proposal.model,
            status="proposed",
            reason=proposal.reason,
            proposed_by="improver",
        )
    )
    _update_round(conn, round_id, status="awaiting_approval", version=number)
    return version(conn, number)


def review(conn: Connection, round_id: str, decision: ReviewIn, handler: str) -> Round:
    round_ = get_round(conn, round_id)
    if round_.status != "awaiting_approval" or round_.version is None:
        raise Rejected(f"Round {round_id} has no proposal waiting for review.")
    if decision.approve:
        _update_config(conn, round_.version, approved_by=handler)
        _update_round(conn, round_id, status="evaluating")
    else:
        if len(decision.note.strip()) < 5:
            raise Rejected("Say why you are rejecting it: the improver uses your note.")
        _update_config(conn, round_.version, status="rejected", approved_by=None)
        _update_round(conn, round_id, status="running", notes=[*round_.notes, decision.note])
    return get_round(conn, round_id)


def settle(conn: Connection, round_id: str, result: SettleIn) -> Round:
    round_ = get_round(conn, round_id)
    if round_.status != "evaluating" or round_.version is None:
        raise Rejected(f"Round {round_id} is not being evaluated.")
    if result.keep:
        conn.execute(
            db.agent_configs.update()
            .where(db.agent_configs.c.status == "current")
            .values(status="superseded")
        )
        _update_config(conn, round_.version, status="current", verdict=result.verdict)
    else:
        _update_config(conn, round_.version, status="rolled_back", verdict=result.verdict)
    return finish_round(
        conn, round_id, "kept" if result.keep else "rolled_back", result.verdict, result.cost_usd
    )


def finish_round(
    conn: Connection,
    round_id: str,
    outcome: str,
    verdict: dict[str, Any] | None = None,
    cost_usd: str | None = None,
) -> Round:
    _update_round(
        conn,
        round_id,
        status="finished",
        outcome=outcome,
        verdict=verdict,
        cost_usd=cost_usd,
        finished_at=datetime.now(UTC),
    )
    return get_round(conn, round_id)


def get_round(conn: Connection, round_id: str) -> Round:
    row = conn.execute(
        select(db.improvement_rounds).where(db.improvement_rounds.c.id == round_id)
    ).first()
    if row is None:
        raise NotFound(f"No improvement round {round_id}")
    round_ = Round(**{**row._asdict(), "notes": row.notes or []})
    if round_.version is not None:
        round_.proposal = version(conn, round_.version)
    return round_


def rounds(conn: Connection) -> list[Round]:
    rows = conn.execute(
        select(db.improvement_rounds.c.id).order_by(db.improvement_rounds.c.started_at.desc())
    ).all()
    return [get_round(conn, row.id) for row in rows]


def _config(conn: Connection, row: Any) -> AgentConfig:
    runs = conn.execute(
        select(db.eval_runs.c.metrics)
        .where(
            db.eval_runs.c.config_version == row.version,
            db.eval_runs.c.set_name == "held_out",
            db.eval_runs.c.status == "finished",
        )
        .order_by(db.eval_runs.c.started_at)
    ).all()
    return AgentConfig(**row._asdict(), held_out=[run.metrics for run in runs if run.metrics])


def _update_config(conn: Connection, number: int, **values: Any) -> None:
    conn.execute(
        db.agent_configs.update().where(db.agent_configs.c.version == number).values(**values)
    )


def _update_round(conn: Connection, round_id: str, **values: Any) -> None:
    conn.execute(
        db.improvement_rounds.update()
        .where(db.improvement_rounds.c.id == round_id)
        .values(**values)
    )
