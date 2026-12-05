"""The agent's only way into the system of record: the backend's HTTP API."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from typing import Any, Protocol

import httpx

from claimhound.config import Settings


class BackendRejected(Exception):
    """The backend refused a request; the message says why, in words the agent can act on."""


class HTTPClient(Protocol):
    """An httpx.Client, or FastAPI's TestClient when the backend runs in-process."""

    def request(
        self, method: str, url: str, *, params: Any = None, json: Any = None, headers: Any = None
    ) -> Any: ...


class ClaimsAPI:
    def __init__(self, http: HTTPClient, lock: threading.Lock | None = None) -> None:
        self.http = http
        self.lock = lock  # set when the HTTP client can't be shared between threads

    @classmethod
    def from_settings(cls, settings: Settings) -> ClaimsAPI:
        return cls(
            httpx.Client(
                base_url=settings.api_url, headers={"X-API-Key": settings.api_key}, timeout=120.0
            )
        )

    def queue(self, status: str = "received", set_name: str = "queue") -> list[dict[str, Any]]:
        return self._call("GET", "/api/claims", params={"set": set_name, "status": status})

    def claim(self, claim_id: str) -> dict[str, Any]:
        return self._call("GET", f"/api/claims/{claim_id}")

    def quote(self, claim_id: str, lines: list[dict[str, Any]]) -> dict[str, Any]:
        return self._call("POST", f"/api/claims/{claim_id}/quotes", json={"lines": lines})

    def decide(self, claim_id: str, decision: dict[str, Any]) -> dict[str, Any]:
        return self._call("POST", f"/api/claims/{claim_id}/decision", json=decision)

    def request_sign_off(self, claim_id: str, decision: dict[str, Any]) -> dict[str, Any]:
        return self._call("POST", f"/api/claims/{claim_id}/sign-off-requests", json=decision)

    def start_eval(
        self, set_name: str, model: str, limit: int | None = None, version: int | None = None
    ) -> dict[str, Any]:
        return self._call(
            "POST",
            "/api/evals",
            json={"set": set_name, "model": model, "limit": limit, "version": version},
        )

    def eval_runs(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/evals")

    def eval_run(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/api/evals/{run_id}")

    def config(self, version: int | None = None) -> dict[str, Any]:
        """A version of the claim agent's configuration: the current one by default."""
        if version is None:
            return self._call("GET", "/api/config")
        return self._call("GET", f"/api/config/versions/{version}")

    def attach_round_thread(self, round_id: str, thread_id: str) -> dict[str, Any]:
        return self._call(
            "POST", f"/api/improvement/rounds/{round_id}/thread", json={"thread_id": thread_id}
        )

    def propose(self, round_id: str, proposal: dict[str, Any]) -> dict[str, Any]:
        return self._call("POST", f"/api/improvement/rounds/{round_id}/proposal", json=proposal)

    def settle_round(
        self, round_id: str, keep: bool, verdict: dict[str, Any], cost: str
    ) -> dict[str, Any]:
        return self._call(
            "POST",
            f"/api/improvement/rounds/{round_id}/settle",
            json={"keep": keep, "verdict": verdict, "cost_usd": cost},
        )

    def finish_round(
        self, round_id: str, outcome: str, verdict: dict[str, Any] | None
    ) -> dict[str, Any]:
        return self._call(
            "POST",
            f"/api/improvement/rounds/{round_id}/finish",
            json={"outcome": outcome, "verdict": verdict},
        )

    def finish_eval(self, run_id: str, claims: list[dict[str, Any]]) -> dict[str, Any]:
        return self._call("POST", f"/api/evals/{run_id}/finish", json={"claims": claims})

    def memories(self, customer_id: str) -> list[dict[str, Any]]:
        return self._call("GET", f"/api/customers/{customer_id}/memories")

    def remember(self, customer_id: str, text: str, claim_id: str | None = None) -> dict[str, Any]:
        return self._call(
            "POST",
            f"/api/customers/{customer_id}/memories",
            json={"text": text, "claim_id": claim_id},
        )

    def finish_dispatch(self, dispatch_id: str, summary: dict[str, Any]) -> dict[str, Any]:
        return self._call(
            "POST", f"/api/dispatches/{dispatch_id}/finish", json={"summary": summary}
        )

    def sign_in(self, email: str, password: str) -> dict[str, Any]:
        """A handler's session, for the command line's review commands."""
        return self._call("POST", "/api/auth/sign-in", json={"email": email, "password": password})

    def review(self, claim_id: str, action: str, note: str, token: str) -> dict[str, Any]:
        """Sign off or send back a claim as the signed-in handler (`action`: sign-off, send-back)."""
        return self._call(
            "POST",
            f"/api/claims/{claim_id}/{action}",
            json={"note": note},
            headers={"Authorization": f"Bearer {token}"},
        )

    def regrade_eval(self, run_id: str) -> dict[str, Any]:
        return self._call("POST", f"/api/evals/{run_id}/regrade")

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        with self.lock or nullcontext():
            response = self.http.request(method, path, **kwargs)
        if response.status_code == 422:
            detail = response.json().get("detail")
            raise BackendRejected(detail if isinstance(detail, str) else str(detail))
        response.raise_for_status()
        return response.json()
