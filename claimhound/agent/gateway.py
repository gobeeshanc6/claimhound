"""The claim agent's operations through the Amazon Bedrock AgentCore Gateway.

Deployed, the claim agent doesn't call the backend directly to read claims, quote, decide or keep
memories: it calls the Gateway, which serves those operations as MCP tools (from the backend's OpenAPI
document), adds the agent's API key from AgentCore Identity, and checks every call against a Cedar
policy first. The policy refuses any direct approval above the approval limit, a third layer beside
the agent's own checks and the backend's. The Gateway authorises callers by IAM, so requests are
signed with the Runtime's role (SigV4). Orchestration calls (the queue, evaluations, dispatch
reports) still go to the backend directly.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any

import httpx2
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from langchain_core.tools import ToolException
from mcp.shared.exceptions import MCPError

from claimhound.agent.client import BackendRejected, ClaimsAPI
from claimhound.context.client import ContextClient


class SigV4(httpx2.Auth):
    """Signs each request with the AWS credentials of whoever runs this (the Runtime's role)."""

    requires_request_body = True

    def __init__(
        self, region: str, service: str = "bedrock-agentcore", session: Any = None
    ) -> None:
        import boto3

        self.region = region
        self.service = service
        self.session = session or boto3.Session()

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, Any, None]:
        credentials = self.session.get_credentials().get_frozen_credentials()
        signed = AWSRequest(
            method=request.method,
            url=str(request.url),
            data=request.content,
            headers={
                "host": request.url.host,
                "content-type": request.headers.get("content-type", "application/json"),
            },
        )
        SigV4Auth(credentials, self.service, self.region).add_auth(signed)
        for header in ("Authorization", "X-Amz-Date", "X-Amz-Security-Token"):
            if header in signed.headers:
                request.headers[header] = signed.headers[header]
        yield request


def gateway_client(url: str, region: str) -> ContextClient:
    from mcp.client.streamable_http import streamable_http_client

    return ContextClient(
        lambda: streamable_http_client(
            url, http_client=httpx2.AsyncClient(auth=SigV4(region), timeout=60.0)
        )
    )


class GatewayClaimsAPI(ClaimsAPI):
    """The claim agent's six operations as Gateway tools; everything else straight to the backend."""

    def __init__(self, direct: ClaimsAPI, gateway: ContextClient, target: str) -> None:
        super().__init__(direct.http, direct.lock)
        self.gateway = gateway
        self.target = target
        self.inputs = {tool.name: tool.input_schema for tool in gateway.tools}

    def claim(self, claim_id: str) -> dict[str, Any]:
        return self._tool("getClaim", {"claim_id": claim_id})

    def quote(self, claim_id: str, lines: list[dict[str, Any]]) -> dict[str, Any]:
        return self._tool("quotePayout", {"claim_id": claim_id}, {"lines": lines})

    def decide(self, claim_id: str, decision: dict[str, Any]) -> dict[str, Any]:
        return self._tool("recordDecision", {"claim_id": claim_id}, decision)

    def request_sign_off(self, claim_id: str, decision: dict[str, Any]) -> dict[str, Any]:
        return self._tool("requestSignOff", {"claim_id": claim_id}, decision)

    def memories(self, customer_id: str) -> list[dict[str, Any]]:
        return self._tool("recallCustomer", {"customer_id": customer_id})  # type: ignore[return-value]

    def remember(self, customer_id: str, text: str, claim_id: str | None = None) -> dict[str, Any]:
        return self._tool(
            "rememberCustomer", {"customer_id": customer_id}, {"text": text, "claim_id": claim_id}
        )

    def _tool(
        self, operation: str, path: dict[str, Any], body: dict[str, Any] | None = None
    ) -> Any:
        name = f"{self.target}___{operation}"
        if name not in self.inputs:
            raise BackendRejected(f"The Gateway offers no tool {name}.")
        arguments = dict(path)
        if body is not None:
            # A Gateway tool takes the request body either as a "body" argument or field by field.
            properties = self.inputs[name].get("properties", {})
            if "body" in properties:
                arguments["body"] = body
            else:
                arguments.update(body)
        try:
            return json.loads(self.gateway.call(name, arguments))
        except ToolException as refused:  # the backend refused it
            raise BackendRejected(str(refused)) from None
        except MCPError as denied:  # the Gateway refused it, e.g. a Cedar policy denied the call
            raise BackendRejected(denied.message) from None
