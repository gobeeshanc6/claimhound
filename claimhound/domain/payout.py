"""The payout engine: what Kibble Mutual pays for a set of classified invoice lines.

Everything here is arithmetic on the plan schedule (wording section 4). Whether a claim is covered
at all is the assessor's judgement; how much it pays never is.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel

from claimhound.domain.plans import Category, Plan

CENT = Decimal("0.01")


def money(value: Decimal | int | float | str) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class PricedLine(BaseModel):
    line_no: int
    description: str
    amount: Decimal
    category: Category


class QuotedLine(PricedLine):
    covered: bool
    note: str


class Payout(BaseModel):
    """A payout worked out step by step, so a handler or a customer can follow it."""

    plan_id: str
    lines: list[QuotedLine]
    claimed_total: Decimal
    accepted_total: Decimal
    sublimit_usage: dict[Category, Decimal]
    excess: Decimal
    co_payment_percent: Decimal
    co_payment: Decimal
    annual_limit_remaining: Decimal
    payout: Decimal
    steps: list[str]


def calculate_payout(
    *,
    plan: Plan,
    lines: list[PricedLine],
    pet_age_years: int,
    paid_this_policy_year: Decimal,
    sublimit_used: dict[Category, Decimal] | None = None,
) -> Payout:
    used = sublimit_used or {}
    quoted: list[QuotedLine] = []
    per_category: dict[Category, Decimal] = defaultdict(Decimal)
    for line in lines:
        covered = line.category in plan.covers
        note = "covered" if covered else f"{line.category.value} is not covered by {plan.name}"
        quoted.append(QuotedLine(**line.model_dump(), covered=covered, note=note))
        if covered:
            per_category[line.category] += money(line.amount)

    claimed_total = money(sum((money(line.amount) for line in lines), Decimal(0)))
    steps = [f"Claimed {claimed_total}."]
    uncovered = claimed_total - sum(per_category.values(), Decimal(0))
    if uncovered:
        steps.append(f"Not covered by the plan: {money(uncovered)}.")

    accepted_total = Decimal(0)
    sublimit_usage: dict[Category, Decimal] = {}
    for category, amount in per_category.items():
        cap = plan.sublimits.get(category)
        if cap is None:
            accepted_total += amount
            continue
        remaining = max(Decimal(0), cap - used.get(category, Decimal(0)))
        accepted = min(amount, remaining)
        sublimit_usage[category] = accepted
        accepted_total += accepted
        if accepted < amount:
            steps.append(
                f"{category.value} sub-limit {money(cap)}, {money(remaining)} left this policy year: "
                f"accepted {money(accepted)} of {money(amount)}."
            )
    accepted_total = money(accepted_total)
    steps.append(f"Accepted vet fees: {accepted_total}.")

    excess = min(plan.excess, accepted_total)
    after_excess = accepted_total - excess
    steps.append(f"Less the excess of {money(plan.excess)}: {money(after_excess)}.")

    percent = plan.co_payment_percent(pet_age_years)
    co_payment = money(after_excess * percent / 100)
    after_co_payment = after_excess - co_payment
    if percent:
        steps.append(
            f"Pet aged {pet_age_years}: co-payment of {percent}% ({co_payment}) leaves "
            f"{money(after_co_payment)}."
        )

    limit_remaining = max(Decimal(0), plan.annual_limit - paid_this_policy_year)
    payout = money(min(after_co_payment, limit_remaining))
    if payout < after_co_payment:
        steps.append(
            f"Annual limit {money(plan.annual_limit)} with {money(paid_this_policy_year)} already "
            f"paid this policy year: capped at {payout}."
        )
    steps.append(f"Payout: {payout}.")

    return Payout(
        plan_id=plan.id,
        lines=quoted,
        claimed_total=claimed_total,
        accepted_total=accepted_total,
        sublimit_usage=sublimit_usage,
        excess=money(excess),
        co_payment_percent=percent,
        co_payment=co_payment,
        annual_limit_remaining=money(limit_remaining),
        payout=payout,
        steps=steps,
    )
