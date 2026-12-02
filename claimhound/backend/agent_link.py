"""How the backend tells the claim agent's service that a handler has reviewed a paused claim."""

from __future__ import annotations

import logging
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
