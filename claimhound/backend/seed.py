"""Load the generated book of business into a fresh database.

uv run -m claimhound.backend.seed
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from claimhound.agent.prompts import ASSESSOR
from claimhound.backend import db
from claimhound.backend.auth import seed_handlers
from claimhound.config import settings

BOOK = Path(__file__).resolve().parents[2] / "data" / "book.json"


def load_book(path: Path = BOOK) -> dict[str, list[dict[str, Any]]]:
    return json.loads(path.read_text())


def seed(
    engine: Engine,
    book: dict[str, list[dict[str, Any]]] | None = None,
    handler_password: str | None = None,
) -> None:
    book = book or load_book()
    db.metadata.drop_all(engine)
    db.metadata.create_all(engine)
    with engine.begin() as conn:
        seed_handlers(conn, handler_password or settings().handler_password)
        conn.execute(
            db.agent_configs.insert().values(
                version=1,
                instructions=ASSESSOR,
                model=settings().agent_model,
                status="current",
                reason="The first version, written by hand.",
                proposed_by="seed",
                approved_by="seed",
            )
        )
        conn.execute(db.customers.insert(), book["customers"])
        conn.execute(db.pets.insert(), [_dates(pet, "date_of_birth") for pet in book["pets"]])
        conn.execute(
            db.policies.insert(), [_dates(p, "start_date", "end_date") for p in book["policies"]]
        )
        conn.execute(db.history.insert(), [_dates(entry, "date") for entry in book["history"]])
        if book["payments"]:
            conn.execute(db.payments.insert(), [_payment(p) for p in book["payments"]])
        if book.get("memories"):
            conn.execute(db.memories.insert(), book["memories"])
        for claim in book["claims"]:
            lines = claim["lines"]
            row = {key: value for key, value in claim.items() if key not in {"lines", "set"}}
            row["set_name"] = claim["set"]
            row["status"] = "received"
            conn.execute(
                db.claims.insert(), _dates(row, "submitted_date", "treatment_date", "invoice_date")
            )
            conn.execute(
                db.invoice_lines.insert(),
                [
                    {
                        "claim_id": claim["id"],
                        "line_no": line["line_no"],
                        "description": line["description"],
                        "amount_cents": db.to_cents(line["amount"]),
                    }
                    for line in lines
                ],
            )


def _dates(row: dict[str, Any], *fields: str) -> dict[str, Any]:
    out = dict(row)
    for field in fields:
        if out.get(field):
            out[field] = date.fromisoformat(out[field])
    return out


def _payment(payment: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": payment["id"],
        "policy_id": payment["policy_id"],
        "claim_id": payment["claim_id"],
        "paid_on": date.fromisoformat(payment["paid_on"]),
        "amount_cents": db.to_cents(payment["amount"]),
        "sublimit_usage_cents": {k: db.to_cents(v) for k, v in payment["sublimit_usage"].items()},
        "approved_by": "seed",
    }


def main() -> None:
    engine = db.make_engine(settings().database_url)
    seed(engine)
    print(f"Seeded {engine.url.render_as_string(hide_password=True)}")


if __name__ == "__main__":
    main()
