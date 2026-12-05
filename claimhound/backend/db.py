"""Tables and the database engine. Money is stored as whole cents so it is exact everywhere."""

from __future__ import annotations

import os
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    func,
)
from sqlalchemy.pool import NullPool, StaticPool

metadata = MetaData()

handlers = Table(
    "handlers",
    metadata,
    Column("id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("email", String, nullable=False, unique=True),
    Column("role", String, nullable=False),  # handler or senior
    Column("password_hash", String, nullable=False),
)

customers = Table(
    "customers",
    metadata,
    Column("id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("email", String, nullable=False),
)

pets = Table(
    "pets",
    metadata,
    Column("id", String, primary_key=True),
    Column("customer_id", ForeignKey("customers.id"), nullable=False),
    Column("name", String, nullable=False),
    Column("species", String, nullable=False),
    Column("breed", String, nullable=False),
    Column("sex", String, nullable=False),
    Column("date_of_birth", Date, nullable=False),
)

policies = Table(
    "policies",
    metadata,
    Column("id", String, primary_key=True),
    Column("customer_id", ForeignKey("customers.id"), nullable=False),
    Column("pet_id", ForeignKey("pets.id"), nullable=False),
    Column("plan_id", String, nullable=False),
    Column("start_date", Date, nullable=False),
    Column("status", String, nullable=False),
    Column("end_date", Date),
)

history = Table(
    "history",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("pet_id", ForeignKey("pets.id"), nullable=False),
    Column("date", Date, nullable=False),
    Column("practice", String, nullable=False),
    Column("note", Text, nullable=False),
)

claims = Table(
    "claims",
    metadata,
    Column("id", String, primary_key=True),
    Column("set_name", String, nullable=False, index=True),
    Column("policy_id", ForeignKey("policies.id"), nullable=False),
    Column("pet_id", ForeignKey("pets.id"), nullable=False),
    Column("submitted_date", Date, nullable=False),
    Column("treatment_date", Date, nullable=False),
    Column("practice", String, nullable=False),
    Column("invoice_number", String, nullable=False),
    Column("invoice_date", Date, nullable=False),
    Column("invoice_pet_name", String, nullable=False),
    Column("vet_notes", Text, nullable=False),
    Column("owner_statement", Text, nullable=False),
    Column("history_supplied", Boolean, nullable=False),
    Column("status", String, nullable=False, default="received"),
    # The claim agent's LangGraph thread, so a handler's review can resume the paused graph.
    Column("agent_thread_id", String),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
)

invoice_lines = Table(
    "invoice_lines",
    metadata,
    Column("claim_id", ForeignKey("claims.id"), primary_key=True),
    Column("line_no", Integer, primary_key=True),
    Column("description", String, nullable=False),
    Column("amount_cents", Integer, nullable=False),
)

quotes = Table(
    "quotes",
    metadata,
    Column("id", String, primary_key=True),
    Column("claim_id", ForeignKey("claims.id"), nullable=False, index=True),
    Column("categories", JSON, nullable=False),
    Column("result", JSON, nullable=False),
    Column("payout_cents", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

decisions = Table(
    "decisions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("claim_id", ForeignKey("claims.id"), nullable=False, index=True),
    Column("decision", String, nullable=False),
    Column("payout_cents", Integer, nullable=False),
    Column("quote_id", ForeignKey("quotes.id")),
    Column("reason_code", String, nullable=False),
    Column("clause", String, nullable=False),
    Column("rationale", Text, nullable=False),
    Column("decided_by", String, nullable=False),
    # The agent's investigation: each tool it called, with what it asked and a summary of the answer.
    Column("trace", JSON, nullable=False, default=list),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

reviews = Table(
    "reviews",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("claim_id", ForeignKey("claims.id"), nullable=False, index=True),
    Column("action", String, nullable=False),  # sign_off or send_back
    Column("handler", String, nullable=False),
    Column("note", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

payments = Table(
    "payments",
    metadata,
    Column("id", String, primary_key=True),
    Column("policy_id", ForeignKey("policies.id"), nullable=False, index=True),
    Column("claim_id", ForeignKey("claims.id")),
    Column("paid_on", Date, nullable=False),
    Column("amount_cents", Integer, nullable=False),
    Column("sublimit_usage_cents", JSON, nullable=False),
    Column("approved_by", String),
)


memories = Table(
    "memories",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("customer_id", ForeignKey("customers.id"), nullable=False, index=True),
    Column("claim_id", String),  # the claim it came from, when it came from one
    Column("text", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

handler_notes = Table(
    "handler_notes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("handler_id", ForeignKey("handlers.id"), nullable=False, index=True),
    Column("text", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

dispatches = Table(
    "dispatches",
    metadata,
    Column("id", String, primary_key=True),
    Column("requested_by", String, nullable=False),
    Column("max_agents", Integer, nullable=False),
    Column("claims", Integer, nullable=False),
    Column("status", String, nullable=False),  # running or finished
    Column("summary", JSON),
    Column("started_at", DateTime(timezone=True), server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
)

agent_configs = Table(
    "agent_configs",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("instructions", Text, nullable=False),
    Column("model", String, nullable=False),
    # current, proposed, rejected, rolled_back or superseded
    Column("status", String, nullable=False),
    Column("reason", Text, nullable=False),
    Column("proposed_by", String, nullable=False),
    Column("approved_by", String),
    Column("verdict", JSON),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

improvement_rounds = Table(
    "improvement_rounds",
    metadata,
    Column("id", String, primary_key=True),
    # running, awaiting_approval, evaluating or finished
    Column("status", String, nullable=False),
    Column("started_by", String, nullable=False),
    Column("version", Integer),  # the version this round proposed
    Column("thread_id", String),  # the improver's LangGraph thread, for resuming after review
    Column("notes", JSON, nullable=False, default=list),  # handlers' notes on rejected proposals
    Column("outcome", String),  # kept, rolled_back, rejected or failed
    Column("verdict", JSON),
    Column("cost_usd", String),
    Column("started_at", DateTime(timezone=True), server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
)

eval_runs = Table(
    "eval_runs",
    metadata,
    Column("id", String, primary_key=True),
    Column("set_name", String, nullable=False),
    Column("model", String, nullable=False),
    Column("config_version", Integer),  # the agent configuration evaluated
    Column("status", String, nullable=False),  # running or finished
    Column("claims", Integer, nullable=False),
    Column("metrics", JSON),
    Column("started_at", DateTime(timezone=True), server_default=func.now()),
    Column("finished_at", DateTime(timezone=True)),
)

eval_items = Table(
    "eval_items",
    metadata,
    Column("run_id", ForeignKey("eval_runs.id"), primary_key=True),
    Column("claim_id", ForeignKey("claims.id"), primary_key=True),  # the run's copy of the claim
    Column("source_id", String, nullable=False),  # the labelled claim it was copied from
    Column("result", JSON),  # expected, actual, score, judge's verdict and telemetry
)


def to_cents(amount: Decimal | str) -> int:
    return int((Decimal(str(amount)) * 100).to_integral_value())


def from_cents(cents: int) -> Decimal:
    return (Decimal(cents) / 100).quantize(Decimal("0.01"))


def make_engine(url: str) -> Engine:
    if url in {"sqlite://", "sqlite:///:memory:"}:
        return create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    if url.startswith("sqlite"):  # evaluations write from many threads at once: wait for the lock
        return create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})
    # Postgres. Connection poolers such as Supabase's don't keep prepared statements between
    # transactions, so psycopg must not prepare any. On Lambda each instance serves one request at
    # a time and may be frozen between them: open a connection per request instead of pooling.
    options: dict = {"connect_args": {"prepare_threshold": None}, "pool_pre_ping": True}
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        options["poolclass"] = NullPool
    return create_engine(url, **options)
