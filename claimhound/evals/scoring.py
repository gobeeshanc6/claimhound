"""Scoring a decision against its label, and the measures that matter to Kibble Mutual.

The cost of mistakes is a business cost, separate from what the model costs to run:

- a wrongful decline (should have paid, declined) costs $750 in complaint handling, remediation and
  regulatory exposure;
- a wrongful approval (should have declined or referred, approved) costs what it paid out;
- a correct approval for the wrong amount costs the difference;
- a missed referral (should have been referred, was decided) costs $300 for the fraud or evidence
  risk, plus anything it paid out;
- a needless referral, or a claim the agent could not decide, costs $60 of a handler's time.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel

WRONGFUL_DECLINE = Decimal(750)
MISSED_REFERRAL = Decimal(300)
NEEDLESS_REFERRAL = Decimal(60)


class Expected(BaseModel):
    decision: str
    payout: Decimal
    reason_code: str
    clause: str
    reason: str


class Actual(BaseModel):
    decision: str | None  # None: the agent never recorded a decision
    payout: Decimal = Decimal(0)
    reason_code: str | None = None
    clause: str | None = None
    rationale: str = ""


class Score(BaseModel):
    correct: bool  # right decision and, for an approval, the payout to the cent
    decision_correct: bool
    reason_correct: bool
    clause_correct: bool
    cost_of_mistake: Decimal
    mistake: str | None


def score(expected: Expected, actual: Actual) -> Score:
    decision_correct = actual.decision == expected.decision
    payout_correct = expected.decision != "approve" or actual.payout == expected.payout
    correct = decision_correct and payout_correct
    cost, mistake = _cost(expected, actual, decision_correct)
    return Score(
        correct=correct,
        decision_correct=decision_correct,
        reason_correct=actual.reason_code == expected.reason_code,
        clause_correct=actual.clause == expected.clause,
        cost_of_mistake=cost,
        mistake=mistake,
    )


def _cost(expected: Expected, actual: Actual, decision_correct: bool) -> tuple[Decimal, str | None]:
    if actual.decision is None:
        return NEEDLESS_REFERRAL, "not decided"
    if decision_correct:
        if expected.decision == "approve" and actual.payout != expected.payout:
            return abs(actual.payout - expected.payout), "wrong amount"
        return Decimal(0), None
    if expected.decision == "refer":
        paid = actual.payout if actual.decision == "approve" else Decimal(0)
        return MISSED_REFERRAL + paid, "missed referral"
    if actual.decision == "refer":
        return NEEDLESS_REFERRAL, "needless referral"
    if expected.decision == "approve":  # declined instead
        return WRONGFUL_DECLINE, "wrongful decline"
    return actual.payout, "wrongful approval"  # approved a claim that should have been declined


def summarise(items: list[dict[str, Any]]) -> dict[str, Any]:
    """The run's measures from its scored items (each with its score, actual decision and telemetry)."""
    n = len(items)
    if n == 0:
        return {"claims": 0}

    def share(key: str) -> float:
        return round(sum(1 for item in items if item[key]) / n, 4)

    decided = [item for item in items if item["actual"]["decision"] is not None]
    straight_through = sum(1 for item in decided if item["actual"]["decision"] != "refer")
    graded = [item["judge"]["grade"] for item in items if item.get("judge")]
    cost = sum((Decimal(str(item.get("cost_usd") or 0)) for item in items), Decimal(0))
    seconds = sum(float(item.get("seconds") or 0) for item in items)
    mistakes = sum((Decimal(item["cost_of_mistake"]) for item in items), Decimal(0))
    return {
        "claims": n,
        "accuracy": share("correct"),
        "decision_accuracy": share("decision_correct"),
        "reason_accuracy": share("reason_correct"),
        "clause_accuracy": share("clause_correct"),
        "cost_of_mistakes": str(mistakes),
        "cost_of_mistakes_per_claim": str((mistakes / n).quantize(Decimal("0.01"))),
        "straight_through_rate": round(straight_through / n, 4),
        "judge_grade": round(sum(graded) / len(graded), 3) if graded else None,
        "model_cost_usd": str(cost.quantize(Decimal("0.0001"))),
        "model_cost_per_claim_usd": str((cost / n).quantize(Decimal("0.0001"))),
        "seconds_per_claim": round(seconds / n, 1),
    }
