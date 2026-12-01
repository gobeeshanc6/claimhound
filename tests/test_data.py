"""Sanity checks on the generated book of business: the story every record tells must hang together."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
BOOK = json.loads((DATA / "book.json").read_text())
PETS = {pet["id"]: pet for pet in BOOK["pets"]}
POLICIES = {policy["id"]: policy for policy in BOOK["policies"]}


def day(text: str) -> date:
    return date.fromisoformat(text)


def test_policies_start_after_the_pet_is_six_months_old():
    for policy in BOOK["policies"]:
        born = day(PETS[policy["pet_id"]]["date_of_birth"])
        assert day(policy["start_date"]) >= born + timedelta(days=180), policy["id"]


def test_clinical_history_falls_within_the_pets_life():
    for entry in BOOK["history"]:
        born = day(PETS[entry["pet_id"]]["date_of_birth"])
        assert day(entry["date"]) >= born + timedelta(days=60), entry


def test_claims_are_treated_after_birth_and_submitted_after_treatment():
    for claim in BOOK["claims"]:
        born = day(PETS[claim["pet_id"]]["date_of_birth"])
        assert born < day(claim["treatment_date"]) <= day(claim["submitted_date"]), claim["id"]


def test_ids_are_unique_and_every_claim_is_labelled():
    claim_ids = [claim["id"] for claim in BOOK["claims"]]
    assert len(claim_ids) == len(set(claim_ids)) == 104
    labelled = set()
    for set_name in ("queue", "eval", "held_out"):
        labelled |= set(json.loads((DATA / "labels" / f"{set_name}.json").read_text()))
    assert labelled == set(claim_ids)


def test_pre_existing_claims_have_a_related_entry_before_the_policy_started():
    labels = {}
    for set_name in ("queue", "eval", "held_out"):
        labels |= json.loads((DATA / "labels" / f"{set_name}.json").read_text())
    for claim in BOOK["claims"]:
        if labels[claim["id"]]["reason_code"] != "pre_existing":
            continue
        start = day(POLICIES[claim["policy_id"]]["start_date"])
        before = [
            e for e in BOOK["history"] if e["pet_id"] == claim["pet_id"] and day(e["date"]) < start
        ]
        assert before, claim["id"]
