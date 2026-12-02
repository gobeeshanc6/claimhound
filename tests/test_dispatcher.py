from __future__ import annotations

import json
import threading
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.dispatcher import build_dispatcher, dispatch_config
from claimhound.agent.graph import build_claim_graph
from tests.scripted import LabelledModel

LABELS = json.loads((Path(__file__).resolve().parents[1] / "data/labels/queue.json").read_text())
EXPECTED_STATUS = {"decline": "declined", "refer": "referred"}


def expected_status(label: dict) -> str:
    if label["decision"] == "approve":
        return "awaiting_sign_off" if float(label["payout"]) > 1000 else "approved"
    return EXPECTED_STATUS[label["decision"]]


def dispatcher(client: TestClient, model: LabelledModel, saver=None):
    api = ClaimsAPI(client, lock=threading.Lock())  # the in-memory database is one connection
    claim_graph = build_claim_graph(model, api, checkpointer=saver or InMemorySaver())
    return claim_graph, build_dispatcher(claim_graph, api)


def test_dispatch_works_the_whole_queue(client: TestClient):
    _, graph = dispatcher(client, LabelledModel(labels=LABELS))
    state = graph.invoke({}, dispatch_config(5))

    assert state["summary"]["claims"] == 28
    by_claim = {result["claim_id"]: result for result in state["results"]}
    for claim_id, label in LABELS.items():
        assert by_claim[claim_id]["status"] == expected_status(label), claim_id
        assert client.get(f"/api/claims/{claim_id}").json()["status"] == expected_status(label)
    assert state["summary"]["statuses"] == dict(
        Counter(expected_status(label) for label in LABELS.values())
    )


def test_no_more_agents_work_at_once_than_asked_for(client: TestClient):
    model = LabelledModel(labels=LABELS, delay=0.02)
    _, graph = dispatcher(client, model)
    graph.invoke({"claim_ids": list(LABELS)[:12]}, dispatch_config(4))
    assert 1 < model.peak <= 4


def test_a_claim_paused_for_sign_off_is_resumed_on_its_own(client: TestClient):
    big = next(claim_id for claim_id, label in LABELS.items() if float(label["payout"]) > 1000)
    small = next(c for c, label in LABELS.items() if label["decision"] == "decline")
    claim_graph, graph = dispatcher(client, LabelledModel(labels=LABELS))
    state = graph.invoke({"claim_ids": [big, small]}, dispatch_config(2))

    paused = next(r for r in state["results"] if r["claim_id"] == big)
    assert paused["status"] == "awaiting_sign_off"
    assert next(r for r in state["results"] if r["claim_id"] == small)["status"] == "declined"

    review = client.post(f"/api/claims/{big}/sign-off", json={"handler": "Priya Rahman"}).json()
    resumed = claim_graph.invoke(
        Command(
            resume={
                "action": "sign_off",
                "handler": "Priya Rahman",
                "payment_id": review["payment_id"],
            }
        ),
        {"configurable": {"thread_id": paused["thread_id"]}},
    )
    assert resumed["outcome"]["status"] == "approved"


def test_a_failing_claim_does_not_stop_the_batch(client: TestClient):
    _, graph = dispatcher(client, LabelledModel(labels=LABELS))
    state = graph.invoke({"claim_ids": ["CLM-0000", "CLM-2001"]}, dispatch_config(2))
    failed = next(r for r in state["results"] if r["claim_id"] == "CLM-0000")
    assert failed["status"] == "failed" and "404" in failed["error"]
    assert next(r for r in state["results"] if r["claim_id"] == "CLM-2001")["status"] != "failed"


def test_an_empty_queue_reports_nothing_to_do(client: TestClient):
    _, graph = dispatcher(client, LabelledModel(labels=LABELS))
    assert graph.invoke({"claim_ids": []}, dispatch_config(3))["summary"] == {
        "claims": 0,
        "statuses": {},
    }


def test_a_handler_dispatches_the_queue_through_the_agent_service(engine):
    from claimhound.agent.service import create_service
    from claimhound.backend.app import create_app
    from tests.conftest import AGENT_KEY, signed_in

    class ServiceLink:
        """Forwards the backend's dispatch request to an in-process agent service."""

        def __init__(self) -> None:
            self.service: TestClient | None = None

        def start(self, claim_id: str) -> str:
            raise NotImplementedError

        def resume(self, thread_id: str, review: dict) -> None:
            raise NotImplementedError

        def copilot(self, path: str, body: dict | None) -> dict:
            raise NotImplementedError

        def improve(self, round_id: str) -> None:
            raise NotImplementedError

        def resume_improver(self, thread_id: str, review: dict) -> None:
            raise NotImplementedError

        def dispatch(self, dispatch_id: str, max_agents: int) -> None:
            assert self.service is not None
            self.service.post(
                "/dispatches", json={"dispatch_id": dispatch_id, "max_agents": max_agents}
            )

    link = ServiceLink()
    app = create_app(engine, agent_api_key=AGENT_KEY, agent_link=link)
    with TestClient(app, headers={"X-API-Key": AGENT_KEY}) as backend:
        backend.headers.update(signed_in(backend))
        api = ClaimsAPI(backend, lock=threading.Lock())
        claim_graph = build_claim_graph(
            LabelledModel(labels=LABELS), api, checkpointer=InMemorySaver()
        )
        with TestClient(create_service(claim_graph, api)) as service:
            link.service = service
            started = backend.post(
                "/api/dispatches", json={"requested_by": "Priya Rahman", "max_agents": 10}
            )
            assert started.status_code == 202

        finished = backend.get("/api/dispatches").json()[0]
        assert finished["status"] == "finished"
        assert finished["summary"]["claims"] == 28
        assert backend.get("/api/claims", params={"status": "received"}).json() == []
        again = backend.post("/api/dispatches", json={"requested_by": "Priya Rahman"})
        assert again.status_code == 422 and "No claims are waiting" in again.json()["detail"]


def test_dispatch_needs_the_agent_service(client: TestClient, engine):
    from claimhound.backend.app import create_app
    from tests.conftest import signed_in

    with TestClient(create_app(engine, agent_api_key="k", link_agent=False)) as backend:
        response = backend.post("/api/dispatches", json={}, headers=signed_in(backend))
    assert response.status_code == 503
