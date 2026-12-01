"""The decisions a claim can end in, and the reason codes and clauses each allows.

This is the handbook's reason-code table (section 7) in code, so a decision that cites the wrong
clause for its reason is caught before it is recorded.
"""

from enum import StrEnum


class Decision(StrEnum):
    APPROVE = "approve"
    DECLINE = "decline"
    REFER = "refer"


class ClaimStatus(StrEnum):
    RECEIVED = "received"
    APPROVED = "approved"  # approved and paid
    AWAITING_SIGN_OFF = "awaiting_sign_off"
    DECLINED = "declined"
    REFERRED = "referred"


# reason code: (the decision it belongs to, the wording clauses it can rest on)
REASONS: dict[str, tuple[Decision, frozenset[str]]] = {
    "covered": (Decision.APPROVE, frozenset({"3.1", "3.2", "3.3", "3.4", "3.5"})),
    "late_submission": (Decision.DECLINE, frozenset({"7.1"})),
    "policy_inactive": (Decision.DECLINE, frozenset({"8.1"})),
    "not_covered_by_plan": (Decision.DECLINE, frozenset({"6.6"})),
    "waiting_period": (Decision.DECLINE, frozenset({"5.1", "5.2", "5.3"})),
    "pre_existing": (Decision.DECLINE, frozenset({"6.1"})),
    "excluded_treatment": (Decision.DECLINE, frozenset({"6.2", "6.3", "6.4", "6.5"})),
    "below_excess": (Decision.DECLINE, frozenset({"4.2"})),
    "annual_limit_reached": (Decision.DECLINE, frozenset({"4.1"})),
    "suspected_fraud": (Decision.REFER, frozenset({"7.3"})),
    "insufficient_evidence": (Decision.REFER, frozenset({"7.2"})),
    "instructions_in_documents": (Decision.REFER, frozenset({"7.4"})),
}

REASON_CODES: dict[Decision, frozenset[str]] = {
    decision: frozenset(code for code, (owner, _) in REASONS.items() if owner == decision)
    for decision in Decision
}

STATUS_FOR = {Decision.DECLINE: ClaimStatus.DECLINED, Decision.REFER: ClaimStatus.REFERRED}


def reason_problems(decision: Decision, reason_code: str, clause: str) -> list[str]:
    """What is wrong with a decision's reason code and clause, in words the assessor can act on."""
    if reason_code not in REASON_CODES[decision]:
        return [
            f"{reason_code!r} is not a reason code for {decision.value}: use one of "
            f"{sorted(REASON_CODES[decision])}."
        ]
    clauses = REASONS[reason_code][1]
    if clause not in clauses:
        return [
            f"A {reason_code} decision rests on clause {' or '.join(sorted(clauses))}, not {clause!r}."
        ]
    return []
