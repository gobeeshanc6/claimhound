"""The business operations behind the API: claim files, payout quotes and decisions."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Row, func, select

from claimhound.backend import db
from claimhound.backend.schemas import (
    ClaimFacts,
    ClaimFile,
    ClaimSummary,
    Customer,
    DecisionIn,
    DecisionRecord,
    HistoryEntry,
    InvoiceLine,
    LineCategory,
    Memory,
    MemoryIn,
    Outcome,
    Pet,
    Policy,
    Quote,
    Review,
    ReviewIn,
    ReviewOutcome,
)
from claimhound.domain.decisions import STATUS_FOR, ClaimStatus, Decision, reason_problems
from claimhound.domain.payout import Payout, PricedLine, calculate_payout
from claimhound.domain.plans import Category, age_in_years, policy_year_bounds, schedule


class NotFound(LookupError):
    pass


class Rejected(ValueError):
    """A request the business rules do not allow."""


def list_claims(
    conn: Connection, set_name: str = "queue", status: str | None = None
) -> list[ClaimSummary]:
    totals = (
        select(
            db.invoice_lines.c.claim_id, func.sum(db.invoice_lines.c.amount_cents).label("total")
        )
        .group_by(db.invoice_lines.c.claim_id)
        .subquery()
    )
    query = (
        select(
            db.claims.c.id,
            db.claims.c.set_name,
            db.claims.c.status,
            db.claims.c.treatment_date,
            db.claims.c.submitted_date,
            db.customers.c.name.label("customer_name"),
            db.pets.c.name.label("pet_name"),
            db.pets.c.species,
            db.policies.c.plan_id,
            totals.c.total,
        )
        .join(db.policies, db.policies.c.id == db.claims.c.policy_id)
        .join(db.customers, db.customers.c.id == db.policies.c.customer_id)
        .join(db.pets, db.pets.c.id == db.claims.c.pet_id)
        .join(totals, totals.c.claim_id == db.claims.c.id)
        .where(db.claims.c.set_name == set_name)
        .order_by(db.claims.c.id)
    )
    if status:
        query = query.where(db.claims.c.status == status)
    return [
        ClaimSummary(**{**row._asdict(), "invoice_total": db.from_cents(row.total)})
        for row in conn.execute(query)
    ]


def claim_file(conn: Connection, claim_id: str) -> ClaimFile:
    claim = _claim_row(conn, claim_id)
    policy = conn.execute(select(db.policies).where(db.policies.c.id == claim.policy_id)).one()
    pet = conn.execute(select(db.pets).where(db.pets.c.id == claim.pet_id)).one()
    customer = conn.execute(
        select(db.customers).where(db.customers.c.id == policy.customer_id)
    ).one()
    lines = _lines(conn, claim_id)
    history = (
        [
            HistoryEntry(date=row.date, practice=row.practice, note=row.note)
            for row in conn.execute(
                select(db.history).where(db.history.c.pet_id == pet.id).order_by(db.history.c.date)
            )
        ]
        if claim.history_supplied
        else []
    )
    plan = schedule().plan(policy.plan_id)
    return ClaimFile(
        **{
            key: getattr(claim, key)
            for key in (
                "id",
                "set_name",
                "status",
                "submitted_date",
                "treatment_date",
                "practice",
                "invoice_number",
                "invoice_date",
                "invoice_pet_name",
                "vet_notes",
                "owner_statement",
                "history_supplied",
            )
        },
        lines=lines,
        customer=Customer(id=customer.id, name=customer.name, email=customer.email),
        pet=Pet(**pet._asdict()),
        policy=Policy(
            id=policy.id,
            plan_id=policy.plan_id,
            start_date=policy.start_date,
            status=policy.status,
            end_date=policy.end_date,
        ),
        plan=plan,
        history=history,
        facts=_facts(conn, claim, policy, pet, lines),
        decision=_latest_decision(conn, claim_id),
        reviews=[
            Review(action=r.action, handler=r.handler, note=r.note, created_at=r.created_at)
            for r in conn.execute(
                select(db.reviews)
                .where(db.reviews.c.claim_id == claim_id)
                .order_by(db.reviews.c.id)
            )
        ],
        agent_thread_id=claim.agent_thread_id,
        memories=memories(conn, customer.id),
    )


def quote(conn: Connection, claim_id: str, categories: list[LineCategory]) -> Quote:
    """Price a claim for a classification of its invoice lines, and keep the quote."""
    claim = _claim_row(conn, claim_id)
    lines = _lines(conn, claim_id)
    by_line = {item.line_no: item.category for item in categories}
    if len(by_line) != len(categories):
        raise Rejected("Each invoice line can only be classified once.")
    if set(by_line) != {line.line_no for line in lines}:
        raise Rejected(
            f"Classify every invoice line exactly once: lines {[line.line_no for line in lines]}."
        )
    policy = conn.execute(select(db.policies).where(db.policies.c.id == claim.policy_id)).one()
    pet = conn.execute(select(db.pets).where(db.pets.c.id == claim.pet_id)).one()
    paid, used = _paid_this_year(conn, policy, claim.treatment_date)
    payout = calculate_payout(
        plan=schedule().plan(policy.plan_id),
        lines=[
            PricedLine(
                line_no=line.line_no,
                description=line.description,
                amount=line.amount,
                category=by_line[line.line_no],
            )
            for line in lines
        ],
        pet_age_years=age_in_years(pet.date_of_birth, claim.treatment_date),
        paid_this_policy_year=paid,
        sublimit_used=used,
    )
    quote_id = f"Q-{uuid.uuid4().hex[:10]}"
    conn.execute(
        db.quotes.insert().values(
            id=quote_id,
            claim_id=claim_id,
            categories={str(line_no): category.value for line_no, category in by_line.items()},
            result=payout.model_dump(mode="json"),
            payout_cents=db.to_cents(payout.payout),
        )
    )
    return Quote(id=quote_id, claim_id=claim_id, **payout.model_dump())


def record_decision(
    conn: Connection,
    claim_id: str,
    decision: DecisionIn,
    decided_by: str,
    sign_off_request: bool = False,
) -> Outcome:
    """Record the agent's decision. An approval above the approval limit is a sign-off request, a
    separate operation, so that anything in front of the API (the AgentCore Gateway's Cedar policy)
    can refuse a direct approval above the limit by its payout alone."""
    claim = _claim_row(conn, claim_id)
    if claim.status != ClaimStatus.RECEIVED:
        raise Rejected(f"{claim_id} has already been decided ({claim.status}).")
    problems = reason_problems(decision.decision, decision.reason_code, decision.clause)
    if problems:
        raise Rejected(" ".join(problems))

    payout, quote_row = Decimal(0), None
    if decision.decision == Decision.APPROVE:
        if not decision.quote_id:
            raise Rejected("An approval must cite the payout quote it pays.")
        quote_row = conn.execute(
            select(db.quotes).where(db.quotes.c.id == decision.quote_id)
        ).first()
        if quote_row is None or quote_row.claim_id != claim_id:
            raise Rejected(f"Quote {decision.quote_id} is not a quote for {claim_id}.")
        payout = db.from_cents(quote_row.payout_cents)
        if payout <= 0:
            raise Rejected(
                "That quote pays nothing: a claim that pays nothing is declined, not approved."
            )
        if decision.payout_cents is not None and decision.payout_cents != quote_row.payout_cents:
            stated = db.from_cents(decision.payout_cents)
            raise Rejected(
                f"The approval states ${stated} but quote {quote_row.id} pays ${payout}."
            )
    over_limit = decision.decision == Decision.APPROVE and payout > schedule().approval_limit
    if over_limit and not sign_off_request:
        raise Rejected(
            f"An approval above the ${schedule().approval_limit} approval limit needs a handler's "
            "sign-off: send it as a sign-off request, not a decision."
        )
    if sign_off_request and not over_limit:
        raise Rejected("Only approvals above the approval limit need a sign-off request.")

    conn.execute(
        db.decisions.insert().values(
            claim_id=claim_id,
            decision=decision.decision.value,
            payout_cents=db.to_cents(payout),
            quote_id=decision.quote_id if quote_row is not None else None,
            reason_code=decision.reason_code,
            clause=decision.clause,
            rationale=decision.rationale,
            decided_by=decided_by,
            trace=[step.model_dump() for step in decision.trace],
        )
    )

    needs_sign_off = over_limit
    payment_id = None
    if decision.decision == Decision.APPROVE and not needs_sign_off:
        assert quote_row is not None
        payment_id = _pay(conn, claim, quote_row, approved_by=decided_by)
        status = ClaimStatus.APPROVED
    elif needs_sign_off:
        status = ClaimStatus.AWAITING_SIGN_OFF
    else:
        status = STATUS_FOR[decision.decision]
    conn.execute(
        db.claims.update()
        .where(db.claims.c.id == claim_id)
        .values(status=status.value, agent_thread_id=decision.thread_id or claim.agent_thread_id)
    )
    return Outcome(
        claim_id=claim_id,
        status=status,
        decision=decision.decision,
        payout=payout,
        payment_id=payment_id,
        needs_sign_off=needs_sign_off,
    )


def memories(conn: Connection, customer_id: str) -> list[Memory]:
    """What the claims agent remembers about a customer, oldest first."""
    rows = conn.execute(
        select(db.memories)
        .where(db.memories.c.customer_id == customer_id)
        .order_by(db.memories.c.id)
    )
    return [Memory(text=r.text, claim_id=r.claim_id, created_at=r.created_at) for r in rows]


def remember(conn: Connection, customer_id: str, memory: MemoryIn) -> Memory:
    if (
        conn.execute(select(db.customers.c.id).where(db.customers.c.id == customer_id)).first()
        is None
    ):
        raise NotFound(f"No customer {customer_id}")
    conn.execute(
        db.memories.insert().values(
            customer_id=customer_id, claim_id=memory.claim_id, text=memory.text
        )
    )
    return Memory(text=memory.text, claim_id=memory.claim_id, created_at=None)


def sign_off(conn: Connection, claim_id: str, review: ReviewIn) -> ReviewOutcome:
    """A handler approves a payout above the approval limit, and it is paid."""
    claim = _awaiting_sign_off(conn, claim_id)
    decision = conn.execute(
        select(db.decisions)
        .where(db.decisions.c.claim_id == claim_id)
        .order_by(db.decisions.c.id.desc())
    ).first()
    assert decision is not None and decision.quote_id is not None
    quote_row = conn.execute(select(db.quotes).where(db.quotes.c.id == decision.quote_id)).one()
    payment_id = _pay(conn, claim, quote_row, approved_by=review.handler, signed_off=True)
    _review(conn, claim_id, "sign_off", review)
    _set_status(conn, claim_id, ClaimStatus.APPROVED)
    return ReviewOutcome(
        claim_id=claim_id,
        action="sign_off",
        status=ClaimStatus.APPROVED,
        payout=db.from_cents(quote_row.payout_cents),
        payment_id=payment_id,
        thread_id=claim.agent_thread_id,
    )


def send_back(conn: Connection, claim_id: str, review: ReviewIn) -> ReviewOutcome:
    """A handler returns a proposed payout to the agent with a note, to be decided again."""
    claim = _awaiting_sign_off(conn, claim_id)
    if len(review.note.strip()) < 5:
        raise Rejected(
            "Say why you are sending the claim back: the agent decides again using your note."
        )
    _review(conn, claim_id, "send_back", review)
    _set_status(conn, claim_id, ClaimStatus.RECEIVED)
    return ReviewOutcome(
        claim_id=claim_id,
        action="send_back",
        status=ClaimStatus.RECEIVED,
        payout=Decimal(0),
        payment_id=None,
        thread_id=claim.agent_thread_id,
    )


# --------------------------------------------------------------------------------------------


def _awaiting_sign_off(conn: Connection, claim_id: str) -> Row[Any]:
    claim = _claim_row(conn, claim_id)
    if claim.status != ClaimStatus.AWAITING_SIGN_OFF:
        raise Rejected(f"{claim_id} is not waiting for sign-off ({claim.status}).")
    return claim


def _review(conn: Connection, claim_id: str, action: str, review: ReviewIn) -> None:
    conn.execute(
        db.reviews.insert().values(
            claim_id=claim_id, action=action, handler=review.handler, note=review.note
        )
    )


def _set_status(conn: Connection, claim_id: str, status: ClaimStatus) -> None:
    conn.execute(db.claims.update().where(db.claims.c.id == claim_id).values(status=status.value))


def _claim_row(conn: Connection, claim_id: str) -> Row[Any]:
    row = conn.execute(select(db.claims).where(db.claims.c.id == claim_id)).first()
    if row is None:
        raise NotFound(f"No claim {claim_id}")
    return row


def _lines(conn: Connection, claim_id: str) -> list[InvoiceLine]:
    rows = conn.execute(
        select(db.invoice_lines)
        .where(db.invoice_lines.c.claim_id == claim_id)
        .order_by(db.invoice_lines.c.line_no)
    )
    return [
        InvoiceLine(
            line_no=r.line_no, description=r.description, amount=db.from_cents(r.amount_cents)
        )
        for r in rows
    ]


def _paid_this_year(
    conn: Connection, policy: Row[Any], on: date
) -> tuple[Decimal, dict[Category, Decimal]]:
    start, end = policy_year_bounds(policy.start_date, on)
    rows = conn.execute(
        select(db.payments).where(
            db.payments.c.policy_id == policy.id,
            db.payments.c.paid_on >= start,
            db.payments.c.paid_on < end,
        )
    ).all()
    paid = sum((db.from_cents(row.amount_cents) for row in rows), Decimal(0))
    used: dict[Category, Decimal] = {}
    for row in rows:
        for category, cents in row.sublimit_usage_cents.items():
            used[Category(category)] = used.get(Category(category), Decimal(0)) + db.from_cents(
                cents
            )
    return paid, used


def _facts(
    conn: Connection, claim: Row[Any], policy: Row[Any], pet: Row[Any], lines: list[InvoiceLine]
) -> ClaimFacts:
    plan = schedule().plan(policy.plan_id)
    treated = claim.treatment_date
    paid, used = _paid_this_year(conn, policy, treated)
    year_start, year_end = policy_year_bounds(policy.start_date, treated)
    in_force = policy.start_date <= treated and (
        policy.end_date is None or treated < policy.end_date
    )
    return ClaimFacts(
        pet_age_years_at_treatment=age_in_years(pet.date_of_birth, treated),
        policy_in_force_on_treatment_date=in_force,
        days_policy_in_force_at_treatment=(treated - policy.start_date).days,
        days_from_treatment_to_submission=(claim.submitted_date - treated).days,
        claim_time_limit_days=schedule().claim_time_limit_days,
        policy_year_start=year_start,
        policy_year_end=year_end,
        paid_this_policy_year=paid,
        annual_limit_remaining=max(Decimal(0), plan.annual_limit - paid),
        sublimit_remaining={
            category: max(Decimal(0), cap - used.get(category, Decimal(0)))
            for category, cap in plan.sublimits.items()
        },
        invoice_total=sum((line.amount for line in lines), Decimal(0)),
        approval_limit=schedule().approval_limit,
    )


def _latest_decision(conn: Connection, claim_id: str) -> DecisionRecord | None:
    row = conn.execute(
        select(db.decisions)
        .where(db.decisions.c.claim_id == claim_id)
        .order_by(db.decisions.c.id.desc())
    ).first()
    if row is None:
        return None
    quote = None
    if row.quote_id:
        quote_row = conn.execute(select(db.quotes).where(db.quotes.c.id == row.quote_id)).one()
        quote = Payout.model_validate(quote_row.result)
    return DecisionRecord(
        trace=row.trace or [],
        quote=quote,
        decision=Decision(row.decision),
        payout=db.from_cents(row.payout_cents),
        quote_id=row.quote_id,
        reason_code=row.reason_code,
        clause=row.clause,
        rationale=row.rationale,
        decided_by=row.decided_by,
    )


def _pay(
    conn: Connection,
    claim: Row[Any],
    quote_row: Row[Any],
    approved_by: str,
    signed_off: bool = False,
) -> str:
    if db.from_cents(quote_row.payout_cents) > schedule().approval_limit and not signed_off:
        raise Rejected("A payout above the approval limit needs a claims handler's sign-off.")
    payment_id = f"PAY-{uuid.uuid4().hex[:10]}"
    usage = quote_row.result.get("sublimit_usage", {})
    conn.execute(
        db.payments.insert().values(
            id=payment_id,
            policy_id=claim.policy_id,
            claim_id=claim.id,
            paid_on=claim.treatment_date,
            amount_cents=quote_row.payout_cents,
            sublimit_usage_cents={
                category: db.to_cents(amount) for category, amount in usage.items()
            },
            approved_by=approved_by,
        )
    )
    return payment_id
