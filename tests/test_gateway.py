"""The claim agent through an AgentCore Gateway: signed requests, tools, and the payout policy."""

from __future__ import annotations

import threading
from typing import Any

import httpx2
import pytest
from botocore.credentials import Credentials
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from claimhound.agent.client import BackendRejected, ClaimsAPI
from claimhound.agent.gateway import GatewayClaimsAPI, SigV4
from claimhound.agent.graph import build_claim_graph
from claimhound.context.client import ContextClient
from tests.scripted import LabelledModel
from tests.test_dispatcher import LABELS, expected_status

TARGET = "claimhound-api"


class FakeSession:
    def get_credentials(self) -> Credentials:
        return Credentials("AKIDEXAMPLE", "secret-example", "session-token")


def test_requests_to_the_gateway_are_signed_with_aws_credentials():
    auth = SigV4("us-east-1", session=FakeSession())
    request = httpx2.Request(
        "POST",
        "https://gw.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp",
        content=b'{"jsonrpc":"2.0"}',
        headers={"content-type": "application/json"},
    )
    signed = next(auth.auth_flow(request))
    assert signed.headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/us-east-1/bedrock-agentcore/aws4_request" in signed.headers["Authorization"]
    assert signed.headers["X-Amz-Security-Token"] == "session-token"


def fake_gateway(backend: TestClient) -> MCPServer:
    """Plays the Gateway: the backend's agent operations as tools, and the Cedar policy's rule."""
    gateway = MCPServer(name="fake-gateway")
    lock = threading.Lock()

    def call(method: str, path: str, body: dict | None = None) -> Any:
        with lock:
            response = backend.request(method, path, json=body)
        if response.status_code >= 400:
            raise ToolError(f"{response.status_code}: {response.json().get('detail')}")
        return response.json()

    @gateway.tool(name=f"{TARGET}___getClaim", structured_output=True)
    def get_claim(claim_id: str) -> dict[str, Any]:
        return call("GET", f"/api/claims/{claim_id}")

    @gateway.tool(name=f"{TARGET}___quotePayout", structured_output=True)
    def quote(claim_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return call("POST", f"/api/claims/{claim_id}/quotes", body)

    @gateway.tool(name=f"{TARGET}___recordDecision", structured_output=True)
    def decide(claim_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("decision") == "approve" and (body.get("payout_cents") or 0) > 100_000:
            raise ToolError("Denied by policy: approvals above $1,000 need a sign-off request.")
        return call("POST", f"/api/claims/{claim_id}/decision", body)

    @gateway.tool(name=f"{TARGET}___requestSignOff", structured_output=True)
    def request_sign_off(claim_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return call("POST", f"/api/claims/{claim_id}/sign-off-requests", body)

    @gateway.tool(name=f"{TARGET}___recallCustomer", structured_output=True)
    def recall(customer_id: str) -> list[dict[str, Any]]:
        return call("GET", f"/api/customers/{customer_id}/memories")

    @gateway.tool(name=f"{TARGET}___rememberCustomer", structured_output=True)
    def remember(customer_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return call("POST", f"/api/customers/{customer_id}/memories", body)

    return gateway


@pytest.fixture
def through_gateway(client: TestClient):
    gateway = ContextClient(fake_gateway(client))
    yield GatewayClaimsAPI(ClaimsAPI(client, lock=threading.Lock()), gateway, TARGET)
    gateway.close()


def test_the_agent_decides_claims_through_the_gateway(client: TestClient, through_gateway):
    graph = build_claim_graph(
        LabelledModel(labels=LABELS), through_gateway, checkpointer=InMemorySaver()
    )
    claims = [
        next(c for c, lab in LABELS.items() if lab["decision"] == d)
        for d in ("approve", "decline", "refer")
    ]
    claims.append(next(c for c, lab in LABELS.items() if float(lab["payout"]) > 1000))
    for claim_id in claims:
        graph.invoke({"claim_id": claim_id}, {"configurable": {"thread_id": claim_id}})
        assert client.get(f"/api/claims/{claim_id}").json()["status"] == expected_status(
            LABELS[claim_id]
        )


def test_the_policy_refuses_a_direct_approval_above_the_limit(client: TestClient, through_gateway):
    claim_id = next(c for c, lab in LABELS.items() if float(lab["payout"]) > 1000)
    lines = [{"line_no": int(n), "category": c} for n, c in LABELS[claim_id]["categories"].items()]
    quote = through_gateway.quote(claim_id, lines)
    approval = {
        "decision": "approve",
        "quote_id": quote["id"],
        "payout_cents": round(float(quote["payout"]) * 100),
        "reason_code": "covered",
        "clause": LABELS[claim_id]["clause"],
        "rationale": "Trying to pay it without a sign-off.",
    }
    with pytest.raises(BackendRejected, match="Denied by policy"):
        through_gateway.decide(claim_id, approval)
    assert client.get(f"/api/claims/{claim_id}").json()["status"] == "received"
    assert through_gateway.request_sign_off(claim_id, approval)["status"] == "awaiting_sign_off"


def test_orchestration_calls_still_go_straight_to_the_backend(through_gateway):
    assert len(through_gateway.queue()) == 28


def test_a_policy_denial_reaches_the_agent_as_a_refusal(client: TestClient):
    """The Gateway answers a call its policies deny with a protocol error, not a tool error."""
    from mcp.shared.exceptions import MCPError

    class DenyingGateway:
        def __init__(self) -> None:
            tool = type("Tool", (), {"name": f"{TARGET}___recordDecision", "input_schema": {}})
            self.tools = [tool()]

        def call(self, name: str, arguments: dict) -> str:
            raise MCPError(code=-32002, message="Tool Execution Denied: policy enforcement")

    api = GatewayClaimsAPI(ClaimsAPI(client), DenyingGateway(), TARGET)  # type: ignore[arg-type]
    with pytest.raises(BackendRejected, match="Tool Execution Denied"):
        api.decide("CLM-2001", {"decision": "approve"})
