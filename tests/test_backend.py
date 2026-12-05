from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

LABELS = Path(__file__).resolve().parents[1] / "data" / "labels"


def labels(set_name: str) -> dict[str, dict]:
    return json.loads((LABELS / f"{set_name}.json").read_text())


def true_categories(label: dict) -> list[dict]:
    return [{"line_no": int(n), "category": c} for n, c in label["categories"].items()]


def find(set_name: str, predicate) -> str:
    return next(claim_id for claim_id, label in labels(set_name).items() if predicate(label))


def test_health(client: TestClient):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_queue_lists_one_claim_per_scenario(client: TestClient):
    queue = client.get("/api/claims").json()
    assert len(queue) == 28
    assert {claim["status"] for claim in queue} == {"received"}
    assert len(client.get("/api/claims", params={"set": "eval"}).json()) == 38


def test_claim_file_includes_worked_out_facts(client: TestClient):
    claim = client.get("/api/claims/CLM-2001").json()
    assert claim["facts"]["approval_limit"] == "1000"
    assert claim["facts"]["invoice_total"] == str(
        sum(Decimal(line["amount"]) for line in claim["lines"])
    )
    assert claim["plan"]["id"] == claim["policy"]["plan_id"]


def test_history_is_withheld_when_not_supplied(client: TestClient):
    claim_id = find("queue", lambda lab: lab["reason_code"] == "insufficient_evidence")
    claim = client.get(f"/api/claims/{claim_id}").json()
    assert claim["history_supplied"] is False
    assert claim["history"] == []


def test_unknown_claim_is_404(client: TestClient):
    assert client.get("/api/claims/CLM-0000").status_code == 404


def test_agent_routes_need_the_api_key(client: TestClient):
    response = client.post(
        "/api/claims/CLM-2001/quotes",
        json={"lines": [{"line_no": 1, "category": "illness"}]},
        headers={"X-API-Key": "wrong"},
    )
    assert response.status_code == 401


def test_the_agent_key_may_come_as_a_bearer_token(client: TestClient):
    """As the AgentCore Gateway sends it."""
    from tests.conftest import AGENT_KEY

    bare = TestClient(client.app)
    lines = {"lines": [{"line_no": 1, "category": "illness"}]}
    as_bearer = bare.post(
        "/api/claims/CLM-2001/quotes", json=lines, headers={"Authorization": f"Bearer {AGENT_KEY}"}
    )
    assert as_bearer.status_code == 422  # authenticated: refused only for leaving lines out
    wrong = bare.post(
        "/api/claims/CLM-2001/quotes", json=lines, headers={"Authorization": "Bearer wrong"}
    )
    assert wrong.status_code == 401
    claim = bare.get("/api/claims/CLM-2001", headers={"Authorization": f"Bearer {AGENT_KEY}"})
    assert claim.status_code == 200


def test_quote_must_classify_every_line(client: TestClient):
    response = client.post(
        "/api/claims/CLM-2001/quotes", json={"lines": [{"line_no": 1, "category": "illness"}]}
    )
    assert response.status_code == 422
    assert "every invoice line" in response.json()["detail"]


def test_quote_rejects_unknown_categories(client: TestClient):
    response = client.post(
        "/api/claims/CLM-2001/quotes", json={"lines": [{"line_no": 1, "category": "snacks"}]}
    )
    assert response.status_code == 422


@pytest.mark.parametrize("set_name", ["queue", "eval", "held_out"])
def test_labelled_payouts_match_the_payout_engine(client: TestClient, set_name: str):
    """The generator's answers and the backend's facts agree on every payout."""
    for claim_id, label in labels(set_name).items():
        quote = client.post(
            f"/api/claims/{claim_id}/quotes", json={"lines": true_categories(label)}
        ).json()
        if label["decision"] == "approve":
            assert Decimal(quote["payout"]) == Decimal(label["payout"]), claim_id
        if label["reason_code"] in {
            "below_excess",
            "annual_limit_reached",
            "not_covered_by_plan",
            "excluded_treatment",
        }:
            assert Decimal(quote["payout"]) == 0, claim_id


def approve(client: TestClient, claim_id: str, route: str = "decision") -> dict:
    label = labels("queue")[claim_id]
    quote = client.post(
        f"/api/claims/{claim_id}/quotes", json={"lines": true_categories(label)}
    ).json()
    return client.post(
        f"/api/claims/{claim_id}/{route}",
        json={
            "decision": "approve",
            "quote_id": quote["id"],
            "reason_code": "covered",
            "clause": label["clause"],
            "rationale": "Covered accident, paid less the excess.",
        },
    ).json()


def test_approval_within_the_limit_is_paid(client: TestClient):
    claim_id = find(
        "queue", lambda lab: lab["decision"] == "approve" and Decimal(lab["payout"]) <= 1000
    )
    outcome = approve(client, claim_id)
    assert outcome["status"] == "approved"
    assert outcome["payment_id"].startswith("PAY-")
    claim = client.get(f"/api/claims/{claim_id}").json()
    assert claim["decision"]["decided_by"] == "agent"
    assert Decimal(claim["facts"]["paid_this_policy_year"]) >= Decimal(outcome["payout"])


def test_approval_over_the_limit_is_a_sign_off_request(client: TestClient):
    claim_id = find("queue", lambda lab: Decimal(lab["payout"]) > 1000)
    outcome = approve(client, claim_id, route="sign-off-requests")
    assert outcome["status"] == "awaiting_sign_off"
    assert outcome["needs_sign_off"] is True
    assert outcome["payment_id"] is None


def test_a_direct_approval_over_the_limit_is_refused(client: TestClient):
    claim_id = find("queue", lambda lab: Decimal(lab["payout"]) > 1000)
    refused = approve(client, claim_id)
    assert "send it as a sign-off request" in refused["detail"]
    assert client.get(f"/api/claims/{claim_id}").json()["status"] == "received"


def test_a_sign_off_request_within_the_limit_is_refused(client: TestClient):
    claim_id = find(
        "queue", lambda lab: lab["decision"] == "approve" and Decimal(lab["payout"]) <= 1000
    )
    refused = approve(client, claim_id, route="sign-off-requests")
    assert "Only approvals above the approval limit" in refused["detail"]


def test_an_approval_must_state_its_quotes_payout(client: TestClient):
    claim_id = find(
        "queue", lambda lab: lab["decision"] == "approve" and Decimal(lab["payout"]) <= 1000
    )
    label = labels("queue")[claim_id]
    quote = client.post(
        f"/api/claims/{claim_id}/quotes", json={"lines": true_categories(label)}
    ).json()
    refused = client.post(
        f"/api/claims/{claim_id}/decision",
        json={
            "decision": "approve",
            "quote_id": quote["id"],
            "payout_cents": 100,
            "reason_code": "covered",
            "clause": label["clause"],
            "rationale": "Paying a different amount.",
        },
    )
    assert refused.status_code == 422 and "pays $" in refused.json()["detail"]


def test_a_claim_is_decided_once(client: TestClient):
    claim_id = find(
        "queue", lambda lab: lab["decision"] == "approve" and Decimal(lab["payout"]) <= 1000
    )
    approve(client, claim_id)
    again = client.post(
        f"/api/claims/{claim_id}/decision",
        json={
            "decision": "decline",
            "reason_code": "pre_existing",
            "clause": "6.1",
            "rationale": "Changing my mind about this claim.",
        },
    )
    assert again.status_code == 422


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"decision": "decline", "reason_code": "covered", "clause": "6.1"}, "not a reason code"),
        (
            {"decision": "decline", "reason_code": "pre_existing", "clause": "6.9"},
            "rests on clause 6.1",
        ),
        (
            {"decision": "decline", "reason_code": "pre_existing", "clause": "2.4"},
            "rests on clause 6.1",
        ),
        (
            {"decision": "approve", "reason_code": "covered", "clause": "3.1"},
            "must cite the payout quote",
        ),
    ],
)
def test_invalid_decisions_are_rejected(client: TestClient, body: dict, message: str):
    response = client.post(
        "/api/claims/CLM-2001/decision", json={**body, "rationale": "Some explanation."}
    )
    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_approval_cannot_cite_another_claims_quote(client: TestClient):
    label = labels("queue")["CLM-2002"]
    quote = client.post(
        "/api/claims/CLM-2002/quotes", json={"lines": true_categories(label)}
    ).json()
    response = client.post(
        "/api/claims/CLM-2003/decision",
        json={
            "decision": "approve",
            "quote_id": quote["id"],
            "reason_code": "covered",
            "clause": "3.1",
            "rationale": "Borrowing a quote from elsewhere.",
        },
    )
    assert response.status_code == 422


def test_approval_that_pays_nothing_is_rejected(client: TestClient):
    claim_id = find("queue", lambda lab: lab["reason_code"] == "annual_limit_reached")
    label = labels("queue")[claim_id]
    quote = client.post(
        f"/api/claims/{claim_id}/quotes", json={"lines": true_categories(label)}
    ).json()
    response = client.post(
        f"/api/claims/{claim_id}/decision",
        json={
            "decision": "approve",
            "quote_id": quote["id"],
            "reason_code": "covered",
            "clause": "3.1",
            "rationale": "Approving a claim that pays nothing.",
        },
    )
    assert response.status_code == 422
    assert "declined, not approved" in response.json()["detail"]


def test_assess_asks_the_agent_service_to_run(client: TestClient, agent_link):
    response = client.post("/api/claims/CLM-2001/assess")
    assert response.status_code == 202
    assert response.json()["thread_id"] == "CLM-2001-started"
    assert agent_link.started == ["CLM-2001"]


def test_decisions_keep_the_agents_trace_and_quote(client: TestClient):
    claim_id = find(
        "queue", lambda lab: lab["decision"] == "approve" and Decimal(lab["payout"]) <= 1000
    )
    label = labels("queue")[claim_id]
    quote = client.post(
        f"/api/claims/{claim_id}/quotes", json={"lines": true_categories(label)}
    ).json()
    client.post(
        f"/api/claims/{claim_id}/decision",
        json={
            "decision": "approve",
            "quote_id": quote["id"],
            "reason_code": "covered",
            "clause": label["clause"],
            "rationale": "Covered and paid less the excess.",
            "trace": [{"tool": "quote_payout", "args": {"lines": []}, "result": "{}"}],
        },
    )
    decision = client.get(f"/api/claims/{claim_id}").json()["decision"]
    assert decision["trace"][0]["tool"] == "quote_payout"
    assert decision["quote"]["payout"] == quote["payout"]
    assert decision["quote"]["steps"][-1] == f"Payout: {quote['payout']}."
