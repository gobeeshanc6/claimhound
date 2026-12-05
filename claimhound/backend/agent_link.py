"""How the backend tells the claim agent's service that a handler has reviewed a paused claim."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Protocol

import httpx

log = logging.getLogger(__name__)


class AgentLink(Protocol):
    def start(self, claim_id: str) -> str: ...

    def resume(self, thread_id: str, review: dict[str, Any]) -> None: ...

    def dispatch(self, dispatch_id: str, max_agents: int) -> None: ...

    def improve(self, round_id: str) -> None: ...

    def resume_improver(self, thread_id: str, review: dict[str, Any]) -> None: ...

    def copilot(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]: ...


class HTTPAgentLink:
    """Posts the review to the agent service, which resumes the paused graph from its checkpoint."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def start(self, claim_id: str) -> str:
        """Ask the agent service to assess a claim; returns the run's thread id."""
        response = httpx.post(f"{self.base_url}/claims/{claim_id}/runs", timeout=10.0)
        response.raise_for_status()
        return response.json()["thread_id"]

    def resume(self, thread_id: str, review: dict[str, Any]) -> None:
        try:
            response = httpx.post(
                f"{self.base_url}/threads/{thread_id}/resume", json=review, timeout=10.0
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            # The review is already recorded and any payment made; the paused graph can be
            # resumed later. Losing the notification must never undo the handler's decision.
            log.warning("Could not resume agent thread %s: %s", thread_id, error)

    def dispatch(self, dispatch_id: str, max_agents: int) -> None:
        """Ask the agent service to work the queue with up to `max_agents` claim agents at once."""
        response = httpx.post(
            f"{self.base_url}/dispatches",
            json={"dispatch_id": dispatch_id, "max_agents": max_agents},
            timeout=10.0,
        )
        response.raise_for_status()

    def improve(self, round_id: str) -> None:
        """Ask the agent service to run an improvement round."""
        response = httpx.post(f"{self.base_url}/improvement/{round_id}", timeout=10.0)
        response.raise_for_status()

    def resume_improver(self, thread_id: str, review: dict[str, Any]) -> None:
        try:
            response = httpx.post(
                f"{self.base_url}/improvement/threads/{thread_id}/resume", json=review, timeout=10.0
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            log.warning("Could not resume improver thread %s: %s", thread_id, error)

    def copilot(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        """Pass a handler's Copilot request on to the agent service (GET when there is no body)."""
        url = f"{self.base_url}/copilot/{path}"
        response = (
            httpx.post(url, json=body, timeout=180.0)
            if body is not None
            else httpx.get(url, timeout=30.0)
        )
        response.raise_for_status()
        return response.json()


class AgentCoreLink:
    """Calls the agent service on Amazon Bedrock AgentCore Runtime, signed with the caller's IAM role.

    Every request names its action (see `AgentOperations.handle`). Background work gets a fresh
    session; a Copilot conversation keeps one session per thread, so its turns share a warm instance.
    """

    def __init__(self, runtime_arn: str, client: Any = None) -> None:
        import boto3
        from botocore.config import Config

        self.runtime_arn = runtime_arn
        # One attempt only: a retried invoke would start a claim run or a Copilot turn twice. The
        # long read timeout covers a Copilot turn, which answers only when the model has finished.
        self.client = client or boto3.client(
            "bedrock-agentcore",
            config=Config(read_timeout=300, retries={"total_max_attempts": 1}),
        )

    def start(self, claim_id: str) -> str:
        return self._invoke({"action": "run_claim", "claim_id": claim_id})["thread_id"]

    def resume(self, thread_id: str, review: dict[str, Any]) -> None:
        self._quietly({"action": "resume", "thread_id": thread_id, "review": review})

    def dispatch(self, dispatch_id: str, max_agents: int) -> None:
        self._invoke({"action": "dispatch", "dispatch_id": dispatch_id, "max_agents": max_agents})

    def improve(self, round_id: str) -> None:
        self._invoke({"action": "improve", "round_id": round_id})

    def resume_improver(self, thread_id: str, review: dict[str, Any]) -> None:
        self._quietly({"action": "resume_improver", "thread_id": thread_id, "review": review})

    def copilot(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        _, thread_id, *rest = path.split("/")
        action = {"messages": "copilot_message", "confirm": "copilot_confirm"}.get(
            rest[0] if rest else "", "copilot_history"
        )
        return self._invoke(
            {"action": action, "thread_id": thread_id, **(body or {})},
            session=f"{thread_id}-conversation".ljust(40, "0"),
        )

    def _invoke(self, payload: dict[str, Any], session: str | None = None) -> dict[str, Any]:
        response = self.client.invoke_agent_runtime(
            agentRuntimeArn=self.runtime_arn,
            runtimeSessionId=session or f"claimhound-{uuid.uuid4().hex}",  # at least 33 characters
            payload=json.dumps(payload).encode(),
            contentType="application/json",
            accept="application/json",
        )
        answer = json.loads(response["response"].read())
        if isinstance(answer, dict) and answer.get("error"):
            raise RuntimeError(
                f"The agent runtime refused {payload.get('action')}: {answer['error']}"
            )
        return answer

    def _quietly(self, payload: dict[str, Any]) -> None:
        """Like resume over HTTP: the handler's review is recorded whether or not this arrives."""
        try:
            self._invoke(payload)
        except Exception as error:
            log.warning(
                "Could not reach the agent runtime for %s: %s", payload.get("action"), error
            )
