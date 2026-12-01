"""Durable human sign-off: the graph pauses above the approval limit and resumes on review."""

from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import ClaimDecision, build_claim_graph
from claimhound.domain.decisions import Decision
from tests.conftest import HANDLER, RecordingLink, signed_in
from tests.scripted import ScriptedModel, last_quote_id, tool_call

LABELS = json.loads((Path(__file__).resolve().parents[1] / "data/labels/queue.json").read_text())
CLAIM_ID, LABEL = next((k, v) for k, v in LABELS.items() if Decimal(v["payout"]) > 1000)
LINES = [{"line_no": int(n), "category": c} for n, c in LABEL["categories"].items()]
THREAD: RunnableConfig = {"configurable": {"thread_id": f"{CLAIM_ID}-t1"}}


def approving_model() -> ScriptedModel:
    return ScriptedModel(
        replies=[tool_call("quote_payout", "c1", lines=LINES), AIMessage("Covered.")],
        decisions=[
            lambda messages: ClaimDecision(
                rationale="Covered; the payout engine applied the excess.",
                decision=Decision.APPROVE,
                reason_code="covered",
                clause=LABEL["clause"],
                quote_id=last_quote_id(messages),
            )
        ],
    )


def pause(client: TestClient, checkpointer) -> dict:
    graph = build_claim_graph(
        approving_model(), ClaimsAPI(client), checkpointer=checkpointer or InMemorySaver()
    )
    return graph.invoke({"claim_id": CLAIM_ID}, THREAD)


def test_large_approval_pauses_for_sign_off(client: TestClient):
    result = pause(client, InMemorySaver())
    assert result["__interrupt__"][0].value["payout"] == LABEL["payout"]
    claim = client.get(f"/api/claims/{CLAIM_ID}").json()
    assert claim["status"] == "awaiting_sign_off"
    assert claim["agent_thread_id"] == f"{CLAIM_ID}-t1"


def test_sign_off_pays_and_resumes_the_thread(client: TestClient, agent_link: RecordingLink):
    saver = InMemorySaver()
    pause(client, saver)

    review = client.post(
        f"/api/claims/{CLAIM_ID}/sign-off", json={"handler": "Priya Rahman"}
    ).json()
    assert review["status"] == "approved"
    assert Decimal(review["payout"]) == Decimal(LABEL["payout"])
    thread_id, sent = agent_link.resumed[0]
    assert thread_id == f"{CLAIM_ID}-t1" and sent["action"] == "sign_off"

    graph = build_claim_graph(ScriptedModel(), ClaimsAPI(client), checkpointer=saver)
    state = graph.invoke(Command(resume=sent), THREAD)
    assert state["outcome"]["status"] == "approved"
    assert state["outcome"]["signed_off_by"] == "Priya Rahman"
    assert state["outcome"]["payment_id"] == review["payment_id"]


def test_send_back_has_the_agent_decide_again_with_the_note(
    client: TestClient, agent_link: RecordingLink
):
    saver = InMemorySaver()
    pause(client, saver)
    note = (
        "The surgery line looks like a duplicate of the consultation; decline it as pre-existing."
    )
    client.post(
        f"/api/claims/{CLAIM_ID}/send-back", json={"note": note}, headers=signed_in(client, HANDLER)
    )
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["status"] == "received"

    second_look = ScriptedModel(
        replies=[AIMessage("Re-reading the history with the handler's note.")],
        decisions=[
            ClaimDecision(
                rationale="On review the condition showed signs before the policy started.",
                decision=Decision.DECLINE,
                reason_code="pre_existing",
                clause="6.1",
            )
        ],
    )
    graph = build_claim_graph(second_look, ClaimsAPI(client), checkpointer=saver)
    state = graph.invoke(Command(resume=agent_link.resumed[0][1]), THREAD)

    notes = [m for m in state["messages"] if isinstance(m, HumanMessage) and note in str(m.content)]
    assert notes and "Ben Okafor" in str(notes[0].content)
    assert state["outcome"]["status"] == "declined"
    claim = client.get(f"/api/claims/{CLAIM_ID}").json()
    assert claim["decision"]["reason_code"] == "pre_existing"
    assert [r["action"] for r in claim["reviews"]] == ["send_back"]


def test_a_paused_claim_resumes_in_a_new_process(client: TestClient, tmp_path: Path):
    path = tmp_path / "checkpoints.db"
    first_process = sqlite3.connect(path, check_same_thread=False)
    pause(client, SqliteSaver(first_process))
    first_process.close()  # the process that paused the claim is gone

    review = client.post(f"/api/claims/{CLAIM_ID}/sign-off", json={"handler": "Priya Rahman"})
    second_process = sqlite3.connect(path, check_same_thread=False)
    graph = build_claim_graph(
        ScriptedModel(), ClaimsAPI(client), checkpointer=SqliteSaver(second_process)
    )
    state = graph.invoke(
        Command(
            resume={
                "action": "sign_off",
                "handler": "Priya Rahman",
                "payment_id": review.json()["payment_id"],
            }
        ),
        THREAD,
    )
    assert state["outcome"]["status"] == "approved"
    assert state["claim"]["id"] == CLAIM_ID  # the whole conversation came back from the checkpoint
    second_process.close()


def test_sign_off_needs_a_claim_waiting_for_it(client: TestClient):
    response = client.post(f"/api/claims/{CLAIM_ID}/sign-off", json={"handler": "Priya Rahman"})
    assert response.status_code == 422
    assert "not waiting for sign-off" in response.json()["detail"]


def test_send_back_needs_a_note(client: TestClient):
    pause(client, InMemorySaver())
    response = client.post(f"/api/claims/{CLAIM_ID}/send-back", json={"handler": "Ben Okafor"})
    assert response.status_code == 422
    assert "Say why" in response.json()["detail"]


def test_payment_above_the_limit_records_who_signed_it_off(client: TestClient, engine):
    from sqlalchemy import select

    from claimhound.backend import db

    pause(client, InMemorySaver())
    client.post(f"/api/claims/{CLAIM_ID}/sign-off", json={"handler": "Priya Rahman"})
    with engine.connect() as conn:
        payment = conn.execute(select(db.payments).where(db.payments.c.claim_id == CLAIM_ID)).one()
    assert payment.approved_by == "Priya Rahman"
    assert db.from_cents(payment.amount_cents) == Decimal(LABEL["payout"])


def test_agent_service_runs_and_resumes_a_claim(client: TestClient):
    from claimhound.agent.service import create_service

    saver = InMemorySaver()
    graph = build_claim_graph(approving_model(), ClaimsAPI(client), checkpointer=saver)
    with TestClient(create_service(graph, ClaimsAPI(client))) as service:
        started = service.post(f"/claims/{CLAIM_ID}/runs")
        assert started.status_code == 202
        thread_id = started.json()["thread_id"]
        assert client.get(f"/api/claims/{CLAIM_ID}").json()["agent_thread_id"] == thread_id

        review = client.post(f"/api/claims/{CLAIM_ID}/sign-off", json={"handler": "Priya Rahman"})
        resumed = service.post(
            f"/threads/{thread_id}/resume",
            json={
                "action": "sign_off",
                "handler": "Priya Rahman",
                "payment_id": review.json()["payment_id"],
            },
        )
        assert resumed.status_code == 202

    final = graph.get_state(RunnableConfig(configurable={"thread_id": thread_id})).values
    assert final["outcome"]["status"] == "approved"


def test_payment_above_the_limit_is_refused_without_sign_off(client: TestClient, engine):
    from sqlalchemy import select

    from claimhound.backend import db, service

    quote = client.post(f"/api/claims/{CLAIM_ID}/quotes", json={"lines": LINES}).json()
    with engine.begin() as conn:
        claim = conn.execute(select(db.claims).where(db.claims.c.id == CLAIM_ID)).one()
        quote_row = conn.execute(select(db.quotes).where(db.quotes.c.id == quote["id"])).one()
        try:
            service._pay(conn, claim, quote_row, approved_by="agent")
        except service.Rejected as refused:
            assert "sign-off" in str(refused)
        else:
            raise AssertionError("paid above the limit without a sign-off")
