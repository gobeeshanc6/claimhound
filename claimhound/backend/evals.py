"""Evaluation runs: copy a labelled set, let the agent decide the copies, score them against the labels.

Each run works on its own copies of the claims and of everything they depend on (customer, pet,
policy, clinical history and earlier payments), so one run's payments never change another's limits.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Connection, Table, select

from claimhound.backend import db
from claimhound.backend.service import NotFound, Rejected
from claimhound.evals.judge import Judge, Verdict
from claimhound.evals.labels import SETS, labels
from claimhound.evals.scoring import Actual, score, summarise


class EvalStarted(BaseModel):
    run_id: str
    claim_ids: list[str]


class ClaimTelemetry(BaseModel):
    claim_id: str
    seconds: float = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    steps: int = 0
    error: str | None = None


class EvalRun(BaseModel):
    id: str
    set_name: str
    model: str
    config_version: int | None = None
    status: str
    claims: int
    metrics: dict[str, Any] | None
    started_at: datetime | None
    finished_at: datetime | None
    items: list[dict[str, Any]] = []


def start(
    conn: Connection,
    set_name: str,
    model: str,
    limit: int | None = None,
    config_version: int | None = None,
) -> EvalStarted:
    if set_name not in SETS:
        raise Rejected(f"Evaluate the {' or '.join(SETS)} set, not {set_name!r}.")
    run_id = f"EV{uuid.uuid4().hex[:6].upper()}"
    copies = _copy_set(conn, set_name, run_id, limit)
    if config_version is None:
        config_version = conn.execute(
            select(db.agent_configs.c.version).where(db.agent_configs.c.status == "current")
        ).scalar()
    conn.execute(
        db.eval_runs.insert().values(
            id=run_id,
            set_name=set_name,
            model=model,
            config_version=config_version,
            status="running",
            claims=len(copies),
        )
    )
    conn.execute(
        db.eval_items.insert(),
        [{"run_id": run_id, "claim_id": copy, "source_id": source} for copy, source in copies],
    )
    return EvalStarted(run_id=run_id, claim_ids=[copy for copy, _ in copies])


def finish(
    conn: Connection, run_id: str, telemetry: list[ClaimTelemetry], judge: Judge | None
) -> EvalRun:
    run = _run_row(conn, run_id)
    expected_by_source = labels(run.set_name)
    seen = {item.claim_id: item for item in telemetry}
    items = conn.execute(select(db.eval_items).where(db.eval_items.c.run_id == run_id)).all()

    scored = []
    for item in items:
        expected = expected_by_source[item.source_id]
        actual = _actual(conn, item.claim_id)
        scored.append((item, expected, actual, score(expected, actual)))

    verdicts = _judge_all(judge, [(expected, actual) for _, expected, actual, _ in scored])

    results = []
    for (item, expected, actual, result), verdict in zip(scored, verdicts, strict=True):
        measured = seen.get(item.claim_id, ClaimTelemetry(claim_id=item.claim_id))
        record = {
            "claim_id": item.claim_id,
            "source_id": item.source_id,
            "expected": expected.model_dump(mode="json"),
            "actual": actual.model_dump(mode="json"),
            **result.model_dump(mode="json"),
            "judge": verdict.model_dump() if verdict else None,
            **measured.model_dump(mode="json", exclude={"claim_id"}),
        }
        results.append(record)
        conn.execute(
            db.eval_items.update()
            .where(db.eval_items.c.run_id == run_id, db.eval_items.c.claim_id == item.claim_id)
            .values(result=record)
        )

    metrics = summarise(results)
    conn.execute(
        db.eval_runs.update()
        .where(db.eval_runs.c.id == run_id)
        .values(status="finished", metrics=metrics, finished_at=datetime.now(UTC))
    )
    return detail(conn, run_id)


def regrade(conn: Connection, run_id: str, judge: Judge | None) -> EvalRun:
    """Score and judge a finished run again from its recorded decisions, keeping its telemetry."""
    items = conn.execute(select(db.eval_items).where(db.eval_items.c.run_id == run_id)).all()
    telemetry = [
        ClaimTelemetry.model_validate({**(item.result or {}), "claim_id": item.claim_id})
        for item in items
    ]
    return finish(conn, run_id, telemetry, judge)


def runs(conn: Connection) -> list[EvalRun]:
    rows = conn.execute(select(db.eval_runs).order_by(db.eval_runs.c.started_at.desc())).all()
    return [_run(row) for row in rows]


def detail(conn: Connection, run_id: str) -> EvalRun:
    run = _run(_run_row(conn, run_id))
    rows = conn.execute(
        select(db.eval_items)
        .where(db.eval_items.c.run_id == run_id)
        .order_by(db.eval_items.c.source_id)
    )
    run.items = [
        row.result or {"claim_id": row.claim_id, "source_id": row.source_id} for row in rows
    ]
    return run


# --------------------------------------------------------------------------------------------


def _copy_set(
    conn: Connection, set_name: str, run_id: str, limit: int | None
) -> list[tuple[str, str]]:
    def new(identifier: str) -> str:
        return f"{run_id}-{identifier}"

    sources = conn.execute(
        select(db.claims)
        .where(db.claims.c.set_name == set_name)
        .order_by(db.claims.c.id)
        .limit(limit)
    ).all()
    copied: set[str] = set()

    def copy_rows(
        table: Table, rows: Sequence[Any], drop: tuple[str, ...] = (), **changes: Any
    ) -> None:
        """Insert copies of rows, with some columns dropped and others changed by a function."""
        if rows:
            conn.execute(
                table.insert(),
                [
                    {
                        **{k: v for k, v in row._asdict().items() if k not in drop},
                        **{k: change(row) for k, change in changes.items()},
                    }
                    for row in rows
                ],
            )

    for claim in sources:
        policy = conn.execute(select(db.policies).where(db.policies.c.id == claim.policy_id)).one()
        pet = conn.execute(select(db.pets).where(db.pets.c.id == claim.pet_id)).one()
        if policy.id not in copied:
            copied.add(policy.id)
            customer = conn.execute(
                select(db.customers).where(db.customers.c.id == policy.customer_id)
            ).one()
            copy_rows(db.customers, [customer], id=lambda r: new(r.id))
            copy_rows(
                db.pets, [pet], id=lambda r: new(r.id), customer_id=lambda r: new(r.customer_id)
            )
            copy_rows(
                db.policies,
                [policy],
                id=lambda r: new(r.id),
                customer_id=lambda r: new(r.customer_id),
                pet_id=lambda r: new(r.pet_id),
            )
            history = conn.execute(select(db.history).where(db.history.c.pet_id == pet.id)).all()
            copy_rows(db.history, history, drop=("id",), pet_id=lambda r: new(r.pet_id))
            payments = conn.execute(
                select(db.payments).where(
                    db.payments.c.policy_id == policy.id, db.payments.c.claim_id.is_(None)
                )
            ).all()
            copy_rows(
                db.payments, payments, id=lambda r: new(r.id), policy_id=lambda r: new(r.policy_id)
            )
        copy_rows(
            db.claims,
            [claim],
            id=lambda r: new(r.id),
            set_name=lambda r: f"eval:{run_id}",
            policy_id=lambda r: new(r.policy_id),
            pet_id=lambda r: new(r.pet_id),
            status=lambda r: "received",
            agent_thread_id=lambda r: None,
        )
        lines = conn.execute(
            select(db.invoice_lines).where(db.invoice_lines.c.claim_id == claim.id)
        ).all()
        copy_rows(db.invoice_lines, lines, claim_id=lambda r: new(r.claim_id))
    return [(new(claim.id), claim.id) for claim in sources]


def _actual(conn: Connection, claim_id: str) -> Actual:
    row = conn.execute(
        select(db.decisions)
        .where(db.decisions.c.claim_id == claim_id)
        .order_by(db.decisions.c.id.desc())
    ).first()
    if row is None:
        return Actual(decision=None)
    return Actual(
        decision=row.decision,
        payout=db.from_cents(row.payout_cents),
        reason_code=row.reason_code,
        clause=row.clause,
        rationale=row.rationale,
    )


def _judge_all(judge: Judge | None, pairs: list[tuple[Any, Actual]]) -> list[Verdict | None]:
    if judge is None:
        return [None] * len(pairs)

    def one(pair: tuple[Any, Actual]) -> Verdict | None:
        expected, actual = pair
        if actual.decision is None:
            return Verdict(reasoning="No decision was recorded.", same_grounds=False, grade=0)
        try:
            return judge(expected, actual)
        except Exception as error:  # a judge failure leaves that claim ungraded, not the run
            return Verdict(reasoning=f"Not graded: {error}", same_grounds=False, grade=0)

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, pairs))


def _run_row(conn: Connection, run_id: str) -> Any:
    row = conn.execute(select(db.eval_runs).where(db.eval_runs.c.id == run_id)).first()
    if row is None:
        raise NotFound(f"No evaluation run {run_id}")
    return row


def _run(row: Any) -> EvalRun:
    return EvalRun(
        id=row.id,
        set_name=row.set_name,
        model=row.model,
        config_version=row.config_version,
        status=row.status,
        claims=row.claims,
        metrics=row.metrics,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )
