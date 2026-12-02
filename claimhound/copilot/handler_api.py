"""The backend, as the signed-in handler sees it: every call carries the handler's own session token.

The Copilot never holds the claim agent's key, so it can do exactly what its handler can and no more:
a handler who cannot sign off large payouts has a Copilot that cannot either.
"""

from __future__ import annotations

from typing import Any

import httpx

from claimhound.agent.client import HTTPClient


class HandlerRefused(Exception):
    """The backend refused the handler: their message says why."""


class HandlerAPI:
    def __init__(self, http: HTTPClient, token: str) -> None:
        self.http = http
        self.token = token

    @classmethod
    def at(cls, base_url: str, token: str) -> HandlerAPI:
        return cls(httpx.Client(base_url=base_url, timeout=30.0), token)

    def me(self) -> dict[str, Any]:
        return self._call("GET", "/api/auth/me")

    def claims(self, status: str | None = None) -> list[dict[str, Any]]:
        return self._call("GET", "/api/claims", params={"status": status} if status else None)

    def claim(self, claim_id: str) -> dict[str, Any]:
        return self._call("GET", f"/api/claims/{claim_id}")

    def assess(self, claim_id: str) -> dict[str, Any]:
        return self._call("POST", f"/api/claims/{claim_id}/assess")

    def dispatch(self, max_agents: int) -> dict[str, Any]:
        return self._call("POST", "/api/dispatches", json={"max_agents": max_agents})

    def dispatches(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/dispatches")

    def sign_off(self, claim_id: str, note: str) -> dict[str, Any]:
        return self._call("POST", f"/api/claims/{claim_id}/sign-off", json={"note": note})

    def send_back(self, claim_id: str, note: str) -> dict[str, Any]:
        return self._call("POST", f"/api/claims/{claim_id}/send-back", json={"note": note})

    def notes(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/me/notes")

    def remember(self, text: str) -> dict[str, Any]:
        return self._call("POST", "/api/me/notes", json={"text": text})

    def evals(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/evals")

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self.http.request(
            method,
            path,
            headers={"Authorization": f"Bearer {self.token}", "X-API-Key": ""},
            **kwargs,
        )
        if response.status_code in (401, 403, 404, 422, 503):
            detail = response.json().get("detail", response.text)
            raise HandlerRefused(detail if isinstance(detail, str) else str(detail))
        response.raise_for_status()
        return response.json()
