from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from claimhound.backend.app import create_app
from claimhound.evals.judge import Verdict
from claimhound.evals.labels import labels
from tests.conftest import AGENT_KEY


def fair_judge(expected, actual) -> Verdict:
    same = actual.reason_code == expected.reason_code
    return Verdict(reasoning="compared", same_grounds=same, grade=3 if same else 1)


@pytest.fixture
def evals_client(engine: Engine):
    app = create_app(engine, agent_api_key=AGENT_KEY, link_agent=False, judge=fair_judge)
    with TestClient(app, headers={"X-API-Key": AGENT_KEY}) as client:
        yield client


def decide_like_the_label(client: TestClient, copy_id: str, source_id: str, set_name: str = "eval"):
    label = labels(set_name)[source_id]
    body = {
        "decision": label.decision,
        "reason_code": label.reason_code,
        "clause": label.clause,
        "rationale": label.reason,
    }
    if label.decision == "approve":
        import json
        from pathlib import Path

        raw = json.loads(
            (Path(__file__).resolve().parents[1] / f"data/labels/{set_name}.json").read_text()
        )
        lines = [
            {"line_no": int(n), "category": c} for n, c in raw[source_id]["categories"].items()
        ]
        body["quote_id"] = client.post(
            f"/api/claims/{copy_id}/quotes", json={"lines": lines}
        ).json()["id"]
    route = "sign-off-requests" if label.payout > 1000 else "decision"
    assert client.post(f"/api/claims/{copy_id}/{route}", json=body).status_code == 200


def test_a_run_copies_the_set_without_touching_the_originals(evals_client: TestClient):
    started = evals_client.post("/api/evals", json={"set": "eval", "model": "test-model"}).json()
    assert len(started["claim_ids"]) == 38
    copy_id = started["claim_ids"][0]
    assert copy_id.startswith(started["run_id"] + "-CLM-3")

    copy = evals_client.get(f"/api/claims/{copy_id}").json()
    original = evals_client.get(f"/api/claims/{copy_id.split('-', 1)[1]}").json()
    assert copy["policy"]["id"] == f"{started['run_id']}-{original['policy']['id']}"
    assert copy["lines"] == original["lines"]
    assert copy["history"] == original["history"]
    assert copy["facts"] == original["facts"]  # the same prior payments, so the same limits
    assert evals_client.get("/api/claims").json()[0]["id"] == "CLM-2001"  # the queue is unchanged


def test_runs_are_isolated_from_each_other(evals_client: TestClient):
    first = evals_client.post("/api/evals", json={"set": "eval", "model": "m"}).json()
    second = evals_client.post("/api/evals", json={"set": "eval", "model": "m"}).json()
    source = next(s for s, label in labels("eval").items() if label.decision == "approve")
    decide_like_the_label(evals_client, f"{first['run_id']}-{source}", source)
    untouched = evals_client.get(f"/api/claims/{second['run_id']}-{source}").json()
    assert (
        untouched["facts"]["paid_this_policy_year"]
        == evals_client.get(f"/api/claims/{source}").json()["facts"]["paid_this_policy_year"]
    )


def test_finishing_scores_every_claim_against_its_label(evals_client: TestClient):
    started = evals_client.post("/api/evals", json={"set": "eval", "model": "test-model"}).json()
    run_id = started["run_id"]
    sources = {copy: copy.split("-", 1)[1] for copy in started["claim_ids"]}
    perfect, wrong, undecided = list(sources)[:30], list(sources)[30:37], list(sources)[37:]
    for copy in perfect:
        decide_like_the_label(evals_client, copy, sources[copy])
    for copy in wrong:  # decline everything, whatever the label says
        evals_client.post(
            f"/api/claims/{copy}/decision",
            json={
                "decision": "decline",
                "reason_code": "pre_existing",
                "clause": "6.1",
                "rationale": "Declining this claim regardless.",
            },
        )

    telemetry = [
        {
            "claim_id": copy,
            "seconds": 10,
            "input_tokens": 1000,
            "output_tokens": 200,
            "cost_usd": "0.0015",
        }
        for copy in sources
    ]
    run = evals_client.post(f"/api/evals/{run_id}/finish", json={"claims": telemetry}).json()

    metrics = run["metrics"]
    assert run["status"] == "finished"
    assert metrics["claims"] == 38
    wrong_but_right = sum(1 for c in wrong if labels("eval")[sources[c]].decision == "decline")
    assert metrics["accuracy"] == round((30 + wrong_but_right) / 38, 4)
    assert metrics["model_cost_usd"] == "0.0570"
    assert Decimal(metrics["cost_of_mistakes"]) > 0
    undecided_item = next(i for i in run["items"] if i["claim_id"] == undecided[0])
    assert undecided_item["mistake"] == "not decided"
    assert undecided_item["judge"]["grade"] == 0
    perfect_item = next(i for i in run["items"] if i["claim_id"] == perfect[0])
    assert perfect_item["correct"] and perfect_item["judge"]["grade"] == 3

    listed = evals_client.get("/api/evals").json()
    assert listed[0]["id"] == run_id and listed[0]["items"] == []


def test_only_labelled_sets_can_be_evaluated(evals_client: TestClient):
    response = evals_client.post("/api/evals", json={"set": "queue", "model": "m"})
    assert response.status_code == 422


def test_eval_routes_that_change_data_need_the_agent_key(evals_client: TestClient):
    response = evals_client.post(
        "/api/evals", json={"set": "eval", "model": "m"}, headers={"X-API-Key": "nope"}
    )
    assert response.status_code == 401


def test_unknown_run_is_404(evals_client: TestClient):
    assert evals_client.get("/api/evals/EVNOPE").status_code == 404


def test_regrading_keeps_the_telemetry_and_judges_again(evals_client: TestClient, engine: Engine):
    started = evals_client.post("/api/evals", json={"set": "eval", "model": "m", "limit": 2}).json()
    assert len(started["claim_ids"]) == 2
    telemetry = [
        {"claim_id": c, "seconds": 12.5, "cost_usd": "0.004"} for c in started["claim_ids"]
    ]
    evals_client.post(f"/api/evals/{started['run_id']}/finish", json={"claims": telemetry})

    run = evals_client.post(f"/api/evals/{started['run_id']}/regrade").json()
    assert run["metrics"]["seconds_per_claim"] == 12.5
    assert run["metrics"]["model_cost_usd"] == "0.0080"
    assert all(item["judge"] is not None for item in run["items"])
