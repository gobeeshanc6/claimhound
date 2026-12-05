"""The agent service on AgentCore Runtime: the backend's link to it and the Runtime entrypoint."""

from __future__ import annotations

import io
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import build_claim_graph
from claimhound.agent.operations import AgentOperations
from claimhound.backend.agent_link import AgentCoreLink
from tests.scripted import LabelledModel
from tests.test_dispatcher import LABELS


class FakeAgentCore:
    """Stands in for boto3's bedrock-agentcore client."""

    def __init__(self, answer: dict) -> None:
        self.answer = answer
        self.calls: list[dict] = []

    def invoke_agent_runtime(self, **request) -> dict:
        self.calls.append({**request, "payload": json.loads(request["payload"])})
        return {"response": io.BytesIO(json.dumps(self.answer).encode())}


def test_the_link_invokes_the_runtime_with_an_action():
    fake = FakeAgentCore({"claim_id": "CLM-1", "thread_id": "CLM-1-abc"})
    link = AgentCoreLink("arn:aws:bedrock-agentcore:us-east-1:1:runtime/claimhound", client=fake)
    assert link.start("CLM-1") == "CLM-1-abc"
    call = fake.calls[0]
    assert call["agentRuntimeArn"].endswith("runtime/claimhound")
    assert call["payload"] == {"action": "run_claim", "claim_id": "CLM-1"}
    assert len(call["runtimeSessionId"]) >= 33


def test_copilot_turns_share_a_session_per_conversation():
    fake = FakeAgentCore({"reply": "hi", "tools": [], "pending": None})
    link = AgentCoreLink("arn", client=fake)
    link.copilot("threads/copilot-H-1-ab/messages", {"text": "hello", "token": "t", "handler": {}})
    link.copilot("threads/copilot-H-1-ab/confirm", {"confirmed": True, "token": "t"})
    link.copilot("threads/copilot-H-1-ab", None)
    assert [c["payload"]["action"] for c in fake.calls] == [
        "copilot_message",
        "copilot_confirm",
        "copilot_history",
    ]
    assert len({c["runtimeSessionId"] for c in fake.calls}) == 1
    assert len(fake.calls[0]["runtimeSessionId"]) >= 33


def test_the_runtimes_refusals_become_errors_but_reviews_stay_quiet():
    link = AgentCoreLink("arn", client=FakeAgentCore({"error": "Unknown action 'x'"}))
    with pytest.raises(RuntimeError, match="Unknown action"):
        link.start("CLM-1")
    link.resume("thread", {"action": "sign_off"})  # logged, not raised: the review is recorded


def test_handle_refuses_unknown_actions_and_missing_fields(client: TestClient):
    ops = AgentOperations(
        ClaimsAPI(client), build_claim_graph(LabelledModel(labels=LABELS), ClaimsAPI(client))
    )
    assert ops.handle({"action": "launch"}, spawn=print) == {"error": "Unknown action 'launch'"}
    assert ops.handle({"action": "run_claim"}, spawn=print) == {
        "error": "run_claim needs 'claim_id'"
    }
    assert ops.handle({"action": "health"}, spawn=print) == {"status": "ok"}


def test_the_runtime_app_runs_a_claim_in_the_background(client: TestClient, monkeypatch):
    from langgraph.checkpoint.memory import InMemorySaver

    import claimhound.agent.runtime as runtime

    api = ClaimsAPI(client, lock=threading.Lock())
    graph = build_claim_graph(
        LabelledModel(labels=LABELS, delay=0.2), api, checkpointer=InMemorySaver()
    )
    monkeypatch.setattr(runtime, "_ops", AgentOperations(api, graph))
    claim_id = next(c for c, label in LABELS.items() if label["decision"] == "decline")

    with TestClient(runtime.app) as agentcore:
        assert agentcore.get("/ping").json()["status"] == "Healthy"
        started = agentcore.post(
            "/invocations", json={"action": "run_claim", "claim_id": claim_id}
        ).json()
        assert started["thread_id"].startswith(claim_id)
        assert agentcore.get("/ping").json()["status"] == "HealthyBusy"  # kept alive while it works
        for _ in range(100):
            if client.get(f"/api/claims/{claim_id}").json()["status"] != "received":
                break
            time.sleep(0.05)
        assert client.get(f"/api/claims/{claim_id}").json()["status"] == "declined"
        for _ in range(50):
            if agentcore.get("/ping").json()["status"] == "Healthy":
                break
            time.sleep(0.05)
        assert agentcore.get("/ping").json()["status"] == "Healthy"
