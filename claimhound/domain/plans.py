"""The plan schedule, loaded from the governed file `context/plans.yaml`."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

CONTEXT_DIR = Path(__file__).resolve().parents[2] / "context"


class Category(StrEnum):
    """What an invoice line is for. The plan decides which categories it pays."""

    ACCIDENT = "accident"
    ILLNESS = "illness"
    DENTAL_ACCIDENT = "dental_accident"
    DENTAL_ILLNESS = "dental_illness"
    COMPLEMENTARY = "complementary"
    BEHAVIOURAL = "behavioural"
    ROUTINE = "routine"
    COSMETIC = "cosmetic"
    BREEDING = "breeding"
    FOOD = "food"


class CoPayment(BaseModel):
    model_config = ConfigDict(frozen=True)

    from_age: int
    percent: Decimal


class Plan(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    annual_limit: Decimal
    excess: Decimal
    covers: frozenset[Category]
    sublimits: dict[Category, Decimal]
    co_payment: CoPayment | None

    def co_payment_percent(self, pet_age_years: int) -> Decimal:
        if self.co_payment is None or pet_age_years < self.co_payment.from_age:
            return Decimal(0)
        return self.co_payment.percent


class WaitingPeriods(BaseModel):
    model_config = ConfigDict(frozen=True)

    accident: int
    illness: int
    cruciate: int


class Schedule(BaseModel):
    model_config = ConfigDict(frozen=True)

    approval_limit: Decimal
    claim_time_limit_days: int
    waiting_periods_days: WaitingPeriods
    plans: dict[str, Plan]

    def plan(self, plan_id: str) -> Plan:
        try:
            return self.plans[plan_id]
        except KeyError:
            raise KeyError(f"Unknown plan {plan_id!r}") from None


def load_schedule(path: Path = CONTEXT_DIR / "plans.yaml") -> Schedule:
    _front_matter, body = yaml.safe_load_all(path.read_text())
    plans = {plan_id: Plan(id=plan_id, **spec) for plan_id, spec in body["plans"].items()}
    return Schedule(
        approval_limit=body["approval_limit"],
        claim_time_limit_days=body["claim_time_limit_days"],
        waiting_periods_days=body["waiting_periods_days"],
        plans=plans,
    )


@cache
def schedule() -> Schedule:
    return load_schedule()


def age_in_years(born: date, on: date) -> int:
    """Whole years between a date of birth and another date."""
    years = on.year - born.year
    if (on.month, on.day) < (born.month, born.day):
        years -= 1
    return years


def policy_year_bounds(start: date, on: date) -> tuple[date, date]:
    """The policy year (wording 2.8) that contains `on`, as [first day, first day of the next)."""
    years = age_in_years(start, on)
    return _add_years(start, years), _add_years(start, years + 1)


def _add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February in a year that has none
        return day.replace(year=day.year + years, day=28)
