"""What the API sends and receives."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from claimhound.domain.decisions import ClaimStatus, Decision
from claimhound.domain.payout import Payout
from claimhound.domain.plans import Category, Plan


class ClaimSummary(BaseModel):
    id: str
    set_name: str
    status: ClaimStatus
    customer_name: str
    pet_name: str
    species: str
    plan_id: str
    treatment_date: date
    submitted_date: date
    invoice_total: Decimal


class InvoiceLine(BaseModel):
    line_no: int
    description: str
    amount: Decimal


class HistoryEntry(BaseModel):
    date: date
    practice: str
    note: str


class Pet(BaseModel):
    id: str
    name: str
    species: str
    breed: str
    sex: str
    date_of_birth: date


class Policy(BaseModel):
    id: str
    plan_id: str
    start_date: date
    status: str
    end_date: date | None


class Customer(BaseModel):
    id: str
    name: str
    email: str


class ClaimFacts(BaseModel):
    """Facts worked out in code, so the assessor never has to do date or money arithmetic."""

    pet_age_years_at_treatment: int
    policy_in_force_on_treatment_date: bool
    days_policy_in_force_at_treatment: int
    days_from_treatment_to_submission: int
    claim_time_limit_days: int
    policy_year_start: date
    policy_year_end: date
    paid_this_policy_year: Decimal
    annual_limit_remaining: Decimal
    sublimit_remaining: dict[Category, Decimal]
    invoice_total: Decimal
    approval_limit: Decimal


class DecisionRecord(BaseModel):
    decision: Decision
    payout: Decimal
    quote_id: str | None
    reason_code: str
    clause: str
    rationale: str
    decided_by: str


class ClaimFile(BaseModel):
    id: str
    set_name: str
    status: ClaimStatus
    submitted_date: date
    treatment_date: date
    practice: str
    invoice_number: str
    invoice_date: date
    invoice_pet_name: str
    vet_notes: str
    owner_statement: str
    lines: list[InvoiceLine]
    customer: Customer
    pet: Pet
    policy: Policy
    plan: Plan
    history_supplied: bool
    history: list[HistoryEntry]
    facts: ClaimFacts
    decision: DecisionRecord | None = None


class LineCategory(BaseModel):
    line_no: int
    category: Category


class QuoteRequest(BaseModel):
    lines: list[LineCategory] = Field(min_length=1)


class Quote(Payout):
    id: str
    claim_id: str


class DecisionIn(BaseModel):
    decision: Decision
    quote_id: str | None = None
    reason_code: str
    clause: str
    rationale: str = Field(min_length=10)


class Outcome(BaseModel):
    claim_id: str
    status: ClaimStatus
    decision: Decision
    payout: Decimal
    payment_id: str | None
    needs_sign_off: bool
