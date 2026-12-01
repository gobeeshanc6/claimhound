from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import ClaimDecision, build_claim_graph, problems_with, render_claim
from claimhound.domain.decisions import Decision
from tests.scripted import ScriptedModel, last_quote_id, tool_call

LABELS = json.loads((Path(__file__).resolve().parents[1] / "data/labels/queue.json").read_text())


def first(predicate) -> tuple[str, dict]:
    return next((claim_id, label) for claim_id, label in LABELS.items() if predicate(label))


def lines_of(label: dict) -> list[dict]:
    return [{"line_no": int(n), "category": c} for n, c in label["categories"].items()]


def approval(label: dict):
    return lambda messages: ClaimDecision(
        rationale="Covered under the plan; the payout engine applied the excess.",
        decision=Decision.APPROVE,
        reason_code="covered",
        clause=label["clause"],
        quote_id=last_quote_id(messages),
    )


def run(client: TestClient, model: ScriptedModel, claim_id: str, **options) -> dict:
    graph = build_claim_graph(model, ClaimsAPI(client), **options)
    return graph.invoke({"claim_id": claim_id})


def test_agent_investigates_quotes_and_records_an_approval(client: TestClient):
    claim_id, label = first(
        lambda lab: lab["decision"] == "approve" and float(lab["payout"]) <= 1000
    )
    model = ScriptedModel(
        replies=[
            tool_call("search_policy_documents", "c1", query="what is covered"),
            tool_call("quote_payout", "c2", lines=lines_of(label)),
            AIMessage("I have what I need."),
        ],
        decisions=[approval(label)],
    )
    state = run(client, model, claim_id)

    assert state["outcome"]["status"] == "approved"
    assert state["outcome"]["payout"] == label["payout"]
    recorded = client.get(f"/api/claims/{claim_id}").json()["decision"]
    assert recorded["decided_by"] == "agent"
    assert recorded["quote_id"] == state["proposal"]["quote_id"]


def test_large_approval_is_recorded_as_awaiting_sign_off(client: TestClient):
    claim_id, label = first(lambda lab: float(lab["payout"]) > 1000)
    model = ScriptedModel(
        replies=[tool_call("quote_payout", "c1", lines=lines_of(label)), AIMessage("Done.")],
        decisions=[approval(label)],
    )
    assert run(client, model, claim_id)["outcome"]["status"] == "awaiting_sign_off"


def test_a_decline_needs_no_quote(client: TestClient):
    claim_id, _ = first(lambda lab: lab["reason_code"] == "pre_existing")
    model = ScriptedModel(
        replies=[
            tool_call("read_policy_section", "c1", document="policy_wording", section="6.1"),
            AIMessage("The history shows it."),
        ],
        decisions=[
            ClaimDecision(
                rationale="Signs of the condition before the policy started.",
                decision=Decision.DECLINE,
                reason_code="pre_existing",
                clause="6.1",
            )
        ],
    )
    state = run(client, model, claim_id)
    assert state["outcome"]["status"] == "declined"
    section = next(m for m in state["messages"] if isinstance(m, ToolMessage))
    assert "Pre-existing conditions" in str(section.content)


def test_an_invalid_decision_goes_back_with_the_reason(client: TestClient):
    claim_id, label = first(
        lambda lab: lab["decision"] == "approve" and float(lab["payout"]) <= 1000
    )
    model = ScriptedModel(
        replies=[
            AIMessage("Looks covered."),
            tool_call("quote_payout", "c1", lines=lines_of(label)),
            AIMessage("Quoted."),
        ],
        decisions=[
            ClaimDecision(
                rationale="Covered, paying the invoice.",
                decision=Decision.APPROVE,
                reason_code="covered",
                clause=label["clause"],
                quote_id="Q-made-up",
            ),
            approval(label),
        ],
    )
    state = run(client, model, claim_id)
    assert state["attempts"] == 1
    feedback = [m for m in state["messages"] if "can't be recorded" in str(m.content)]
    assert feedback and "quote_payout" in str(feedback[0].content)
    assert state["outcome"]["status"] == "approved"


def test_the_agent_gives_up_after_repeated_invalid_decisions(client: TestClient):
    claim_id, _ = first(lambda lab: lab["decision"] == "decline")
    bad = ClaimDecision(
        rationale="Not sure what to do here.",
        decision=Decision.DECLINE,
        reason_code="covered",
        clause="6.1",
    )
    model = ScriptedModel(replies=[AIMessage("Hmm.")] * 3, decisions=[bad] * 3)
    state = run(client, model, claim_id, max_attempts=2)
    assert state["outcome"]["status"] == "left_for_handler"
    assert client.get(f"/api/claims/{claim_id}").json()["status"] == "received"


def test_backend_errors_reach_the_model_as_tool_errors(client: TestClient):
    claim_id, label = first(lambda lab: lab["decision"] == "decline")
    model = ScriptedModel(
        replies=[tool_call("quote_payout", "c1", lines=lines_of(label)[:1]), AIMessage("Noted.")],
        decisions=[
            ClaimDecision(
                rationale=label["reason"],
                decision=Decision.DECLINE,
                reason_code=label["reason_code"],
                clause=label["clause"],
            )
        ],
    )
    state = run(client, model, claim_id)
    error = next(m for m in state["messages"] if isinstance(m, ToolMessage))
    assert error.status == "error"
    assert "every invoice line" in str(error.content)


def test_step_budget_stops_investigation(client: TestClient):
    claim_id, label = first(lambda lab: lab["decision"] == "decline")
    endless = [tool_call("search_policy_documents", f"c{n}", query="excess") for n in range(5)]
    model = ScriptedModel(
        replies=endless,
        decisions=[
            ClaimDecision(
                rationale=label["reason"],
                decision=Decision.DECLINE,
                reason_code=label["reason_code"],
                clause=label["clause"],
            )
        ],
    )
    state = run(client, model, claim_id, max_steps=3)
    assert model.calls == 3
    assert state["outcome"]["status"] == "declined"


def test_problems_with_checks_codes_clauses_and_quotes():
    assert problems_with({"decision": "maybe"}, {}) == ["'maybe' is not approve, decline or refer."]
    approve = {"decision": "approve", "reason_code": "covered", "clause": "3.2", "quote_id": "Q-1"}
    assert problems_with(approve, {"Q-1": "120.00"}) == []
    assert "pays nothing" in problems_with(approve, {"Q-1": "0.00"})[0]
    assert (
        "not a reason code for refer"
        in problems_with({"decision": "refer", "reason_code": "covered", "clause": "7.3"}, {})[0]
    )
    assert (
        "rests on clause 3.1 or 3.2" in problems_with({**approve, "clause": "2.1"}, {"Q-1": "9"})[0]
    )


def test_claim_rendering_hides_the_record_keeping_fields(client: TestClient):
    text = render_claim(client.get("/api/claims/CLM-2001").json())
    assert '"facts"' in text
    assert '"set_name"' not in text
    assert '"status"' not in text.split('"policy"')[0]
