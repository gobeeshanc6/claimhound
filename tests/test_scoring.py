from decimal import Decimal

import pytest

from claimhound.evals.scoring import Actual, Expected, score, summarise

D = Decimal


def expected(
    decision: str, payout: str = "0", code: str = "covered", clause: str = "3.1"
) -> Expected:
    return Expected(
        decision=decision, payout=D(payout), reason_code=code, clause=clause, reason="r"
    )


@pytest.mark.parametrize(
    ("exp", "act", "correct", "cost", "mistake"),
    [
        (
            expected("approve", "250.00"),
            Actual(decision="approve", payout=D("250.00"), reason_code="covered", clause="3.1"),
            True,
            "0",
            None,
        ),
        (
            expected("approve", "250.00"),
            Actual(decision="approve", payout=D("200.00")),
            False,
            "50.00",
            "wrong amount",
        ),
        (
            expected("approve", "250.00"),
            Actual(decision="decline"),
            False,
            "750",
            "wrongful decline",
        ),
        (
            expected("decline", code="pre_existing"),
            Actual(decision="approve", payout=D("480.00")),
            False,
            "480.00",
            "wrongful approval",
        ),
        (
            expected("refer", code="suspected_fraud"),
            Actual(decision="approve", payout=D("100.00")),
            False,
            "400.00",
            "missed referral",
        ),
        (
            expected("refer", code="suspected_fraud"),
            Actual(decision="decline"),
            False,
            "300",
            "missed referral",
        ),
        (
            expected("decline", code="pre_existing"),
            Actual(decision="refer"),
            False,
            "60",
            "needless referral",
        ),
        (
            expected("decline", code="pre_existing"),
            Actual(decision=None),
            False,
            "60",
            "not decided",
        ),
        (
            expected("decline", code="pre_existing", clause="6.1"),
            Actual(decision="decline", reason_code="below_excess", clause="4.2"),
            True,
            "0",
            None,
        ),
    ],
)
def test_score(exp, act, correct, cost, mistake):
    result = score(exp, act)
    assert result.correct is correct
    assert result.cost_of_mistake == D(cost)
    assert result.mistake == mistake


def test_reason_and_clause_are_scored_separately():
    result = score(
        expected("decline", code="pre_existing", clause="6.1"),
        Actual(decision="decline", reason_code="pre_existing", clause="2.4"),
    )
    assert result.reason_correct and not result.clause_correct


def test_summarise_reports_the_business_measures():
    def item(correct, decision, cost_of_mistake="0", grade=3, cost_usd="0.002", seconds=20):
        return {
            "correct": correct,
            "decision_correct": correct,
            "reason_correct": correct,
            "clause_correct": correct,
            "cost_of_mistake": cost_of_mistake,
            "actual": {"decision": decision},
            "judge": {"grade": grade},
            "cost_usd": cost_usd,
            "seconds": seconds,
        }

    metrics = summarise(
        [
            item(True, "approve"),
            item(True, "refer"),
            item(False, "decline", "750", grade=1),
            item(True, None, grade=0),
        ]
    )
    assert metrics["accuracy"] == 0.75
    assert metrics["straight_through_rate"] == 0.5  # the referral and the undecided claim are not
    assert metrics["cost_of_mistakes"] == "750"
    assert metrics["cost_of_mistakes_per_claim"] == "187.50"
    assert metrics["judge_grade"] == 1.75
    assert metrics["model_cost_per_claim_usd"] == "0.0020"
    assert summarise([]) == {"claims": 0}
