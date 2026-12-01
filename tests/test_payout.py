from datetime import date
from decimal import Decimal

import pytest

from claimhound.domain.payout import PricedLine, calculate_payout
from claimhound.domain.plans import Category, age_in_years, policy_year_bounds, schedule

D = Decimal


def line(n: int, amount: str, category: Category) -> PricedLine:
    return PricedLine(line_no=n, description=f"line {n}", amount=D(amount), category=category)


def quote(plan_id: str, lines: list[PricedLine], age: int = 3, paid: str = "0", used=None):
    return calculate_payout(
        plan=schedule().plan(plan_id),
        lines=lines,
        pet_age_years=age,
        paid_this_policy_year=D(paid),
        sublimit_used=used,
    )


def test_schedule_loads_the_three_plans():
    plans = schedule().plans
    assert set(plans) == {"ACCIDENT", "CLASSIC", "PREMIER"}
    assert schedule().approval_limit == D(1000)
    assert plans["CLASSIC"].sublimits == {Category.COMPLEMENTARY: D(500)}


def test_simple_illness_pays_accepted_fees_less_excess():
    result = quote(
        "CLASSIC", [line(1, "85.00", Category.ILLNESS), line(2, "240.50", Category.ILLNESS)]
    )
    assert result.accepted_total == D("325.50")
    assert result.payout == D("175.50")


def test_excluded_lines_are_not_paid():
    result = quote(
        "PREMIER",
        [
            line(1, "300", Category.ACCIDENT),
            line(2, "65", Category.ROUTINE),
            line(3, "55", Category.FOOD),
        ],
    )
    assert [quoted.covered for quoted in result.lines] == [True, False, False]
    assert result.payout == D("200.00")


def test_illness_is_not_covered_on_accident_cover():
    result = quote("ACCIDENT", [line(1, "500", Category.ILLNESS)])
    assert result.accepted_total == D(0)
    assert result.payout == D(0)


def test_fees_below_the_excess_pay_nothing():
    result = quote("CLASSIC", [line(1, "95", Category.ILLNESS)])
    assert result.excess == D("95.00")
    assert result.payout == D(0)


@pytest.mark.parametrize(("age", "expected"), [(7, "850.00"), (8, "680.00"), (12, "680.00")])
def test_classic_co_payment_starts_at_eight(age: int, expected: str):
    result = quote("CLASSIC", [line(1, "1000", Category.ILLNESS)], age=age)
    assert result.payout == D(expected)


def test_premier_co_payment_rounds_to_the_cent():
    result = quote("PREMIER", [line(1, "333.33", Category.ILLNESS)], age=10)
    # 233.33 after the excess, 15% co-payment of 35.00 (34.9995 rounded)
    assert result.co_payment == D("35.00")
    assert result.payout == D("198.33")


def test_sublimit_caps_accepted_fees_before_the_excess():
    result = quote(
        "CLASSIC",
        [line(1, "1200", Category.ACCIDENT), line(2, "700", Category.COMPLEMENTARY)],
        used={Category.COMPLEMENTARY: D("100")},
    )
    assert result.sublimit_usage == {Category.COMPLEMENTARY: D(400)}
    assert result.accepted_total == D(1600)
    assert result.payout == D(1450)


def test_exhausted_sublimit_accepts_nothing_more():
    result = quote(
        "PREMIER", [line(1, "250", Category.BEHAVIOURAL)], used={Category.BEHAVIOURAL: D(500)}
    )
    assert result.payout == D(0)


def test_annual_limit_caps_the_payout():
    result = quote("CLASSIC", [line(1, "2000", Category.ILLNESS)], paid="7500")
    assert result.annual_limit_remaining == D(500)
    assert result.payout == D(500)


def test_reached_annual_limit_pays_nothing():
    result = quote("ACCIDENT", [line(1, "900", Category.ACCIDENT)], paid="4000")
    assert result.payout == D(0)


def test_steps_explain_the_calculation():
    result = quote("CLASSIC", [line(1, "1000", Category.ILLNESS)], age=9, paid="7900")
    assert result.steps[0] == "Claimed 1000.00."
    assert any("co-payment of 20%" in step for step in result.steps)
    assert result.steps[-1] == "Payout: 100.00."


def test_age_in_years_counts_whole_years():
    assert age_in_years(date(2018, 6, 15), date(2026, 6, 14)) == 7
    assert age_in_years(date(2018, 6, 15), date(2026, 6, 15)) == 8


def test_policy_year_contains_the_date():
    assert policy_year_bounds(date(2024, 3, 10), date(2026, 3, 9)) == (
        date(2025, 3, 10),
        date(2026, 3, 10),
    )
    assert policy_year_bounds(date(2024, 2, 29), date(2025, 3, 1)) == (
        date(2025, 2, 28),
        date(2026, 2, 28),
    )
