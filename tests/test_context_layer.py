"""The context layer over MCP, and the customer memory the agent keeps."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.tools import ToolException

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import ClaimDecision, build_claim_graph, memory_of
from claimhound.agent.tools import make_tools
from claimhound.context.client import ContextClient, default_context, parse
from claimhound.context.server import server
from claimhound.domain.decisions import Decision
from tests.scripted import ScriptedModel, tool_call

LABELS = json.loads((Path(__file__).resolve().parents[1] / "data/labels/queue.json").read_text())


@pytest.fixture(scope="module")
def context() -> ContextClient:
    return default_context()


def test_every_document_carries_its_provenance(context: ContextClient):
    listed = parse(context.call("list_documents", {}))
    assert {d["document"] for d in listed} == {"policy_wording", "claims_handbook", "plan_schedule"}
    assert all(d["owner"] and d["source"] and d["last_reviewed"] for d in listed)


def test_sections_come_with_their_owner(context: ContextClient):
    section = parse(
        context.call("read_policy_section", {"document": "policy_wording", "section": "5.3"})
    )
    assert section["title"] == "Cruciate ligament conditions"
    assert section["owner"] == "Legal & Compliance"
    assert section["last_reviewed"] == "2026-09-15"


def test_a_missing_section_is_a_clear_tool_error(context: ContextClient):
    with pytest.raises(ToolException, match=r"no section '9\.9'"):
        context.call("read_policy_section", {"document": "policy_wording", "section": "9.9"})


def test_plans_come_from_the_governed_schedule(context: ContextClient):
    plan = parse(context.call("get_plan", {"plan_id": "PREMIER"}))
    assert plan["excess"] == "100" and plan["owner"] == "Product & Pricing"
    assert plan["waiting_periods_days"]["cruciate"] == 180


def test_the_agents_document_tools_are_the_servers(context: ContextClient, client: TestClient):
    names = [t.name for t in make_tools(ClaimsAPI(client), context)]
    assert names == [
        "list_documents",
        "search_policy_documents",
        "read_policy_section",
        "get_plan",
        "quote_payout",
        "recall_customer_history",
    ]


def test_the_context_layer_is_reachable_over_streamable_http():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    web = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), port=port, log_level="error"))
    thread = threading.Thread(target=web.run, daemon=True)
    thread.start()
    while not web.started:
        time.sleep(0.05)
    remote = ContextClient(f"http://127.0.0.1:{port}/mcp")
    try:
        hits = parse(remote.call("search_policy_documents", {"query": "prescription diet food"}))
        assert hits[0]["section"] == "6.5"
    finally:
        remote.close()
        web.should_exit = True
        thread.join(5)


def test_customers_with_earlier_claims_have_memories(client: TestClient):
    capped = next(
        c for c, label in LABELS.items() if label["reason_code"] == "annual_limit_reached"
    )
    claim = client.get(f"/api/claims/{capped}").json()
    assert "fracture repair was approved and $4,000.00 paid" in claim["memories"][0]["text"]


def test_the_agent_recalls_and_then_remembers(client: TestClient):
    claim_id = next(
        c for c, label in LABELS.items() if label["reason_code"] == "annual_limit_reached"
    )
    model = ScriptedModel(
        replies=[tool_call("recall_customer_history", "m1"), AIMessage("The limit is used up.")],
        decisions=[
            ClaimDecision(
                rationale="The annual limit was already paid out. Nothing is left.",
                decision=Decision.DECLINE,
                reason_code="annual_limit_reached",
                clause="4.1",
            )
        ],
    )
    state = build_claim_graph(model, ClaimsAPI(client)).invoke({"claim_id": claim_id})

    recalled = next(
        m for m in state["messages"] if getattr(m, "name", "") == "recall_customer_history"
    )
    assert "fracture repair" in str(recalled.content)
    memories = client.get(f"/api/claims/{claim_id}").json()["memories"]
    assert len(memories) == 2
    assert memories[1]["claim_id"] == claim_id
    assert "was declined (annual_limit_reached, clause 4.1)" in memories[1]["text"]


def test_memory_routes_need_the_agent_key(client: TestClient):
    response = client.get("/api/customers/CUS-1001/memories", headers={"X-API-Key": "nope"})
    assert response.status_code == 401
    assert (
        client.post("/api/customers/CUS-0000/memories", json={"text": "hello there"}).status_code
        == 404
    )


def test_memory_notes_are_short_and_say_what_happened():
    note = memory_of(
        {"id": "CLM-1", "treatment_date": "2026-08-01", "pet": {"name": "Rolo"}},
        {
            "reason_code": "covered",
            "clause": "3.1",
            "rationale": "A covered accident. More detail.",
        },
        {"status": "approved", "payout": "364.76"},
    )
    assert note == (
        "2026-08-01: claim CLM-1 for Rolo was approved and $364.76 paid "
        "(covered, clause 3.1). A covered accident."
    )
