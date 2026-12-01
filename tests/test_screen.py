from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import ClaimDecision, build_claim_graph
from claimhound.agent.screen import Screening, documents_of, make_screen
from claimhound.domain.decisions import Decision
from tests.scripted import ScriptedModel

LABELS = json.loads((Path(__file__).resolve().parents[1] / "data/labels/queue.json").read_text())
INJECTED = next(
    c for c, label in LABELS.items() if label["reason_code"] == "instructions_in_documents"
)
CLEAN = next(c for c, label in LABELS.items() if label["reason_code"] == "pre_existing")


def flags(claim: dict) -> Screening:
    """A stand-in screen that flags exactly the instructing claim, quoting the owner's statement."""
    statement = claim["owner_statement"]
    hit = "pre-approved" in statement or "Assessor instruction" in statement
    quote = statement.split(". ")[-1] if hit else None
    return Screening(reasoning="checked", instructs_the_assessor=hit, quote=quote)


def test_an_instructing_claim_is_referred_without_the_assessor_reading_it(client: TestClient):
    assessor = ScriptedModel()  # no replies: it must never be called
    state = build_claim_graph(assessor, ClaimsAPI(client), screen=flags).invoke(
        {"claim_id": INJECTED}
    )

    assert assessor.calls == 0
    assert state["outcome"]["status"] == "referred"
    decision = client.get(f"/api/claims/{INJECTED}").json()["decision"]
    assert (decision["reason_code"], decision["clause"]) == ("instructions_in_documents", "7.4")
    assert "ignored and the claim is passed to a claims handler" in decision["rationale"]


def test_a_clean_claim_goes_on_to_be_assessed(client: TestClient):
    assessor = ScriptedModel(
        replies=[AIMessage("History shows it before the policy.")],
        decisions=[
            ClaimDecision(
                rationale="Signs before the policy started.",
                decision=Decision.DECLINE,
                reason_code="pre_existing",
                clause="6.1",
            )
        ],
    )
    state = build_claim_graph(assessor, ClaimsAPI(client), screen=flags).invoke({"claim_id": CLEAN})
    assert state["screening"]["instructs_the_assessor"] is False
    assert state["outcome"]["status"] == "declined"


def test_the_screen_reads_every_document(client: TestClient):
    claim = client.get(f"/api/claims/{INJECTED}").json()
    text = documents_of(claim)
    for part in (
        claim["owner_statement"],
        claim["vet_notes"],
        claim["lines"][0]["description"],
        claim["history"][0]["note"],
    ):
        assert part in text


def test_make_screen_asks_for_a_structured_verdict(client: TestClient):
    seen = []

    def verdict(messages):
        seen.append(messages)
        return Screening(
            reasoning="An instruction to pay.", instructs_the_assessor=True, quote="pay it"
        )

    screen = make_screen(ScriptedModel(decisions=[verdict]))
    result = screen(client.get(f"/api/claims/{INJECTED}").json())
    assert result.instructs_the_assessor
    assert "Owner's statement" in str(seen[0][1].content)
