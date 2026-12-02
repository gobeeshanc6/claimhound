from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from claimhound.backend.app import create_app
from claimhound.backend.db import make_engine
from claimhound.backend.seed import seed

AGENT_KEY = "test-agent-key"
SECRET = "test-secret-that-is-at-least-32-bytes-long"
PASSWORD = "test-password"
SENIOR = "priya.rahman@kibblemutual.example"
HANDLER = "ben.okafor@kibblemutual.example"


def signed_in(client: TestClient, email: str = SENIOR) -> dict[str, str]:
    response = client.post("/api/auth/sign-in", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture
def engine() -> Engine:
    engine = make_engine("sqlite://")
    seed(engine, handler_password=PASSWORD)
    return engine


class RecordingLink:
    """Stands in for the agent service: remembers which paused threads the backend resumed."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.resumed: list[tuple[str, dict[str, Any]]] = []

    def start(self, claim_id: str) -> str:
        self.started.append(claim_id)
        return f"{claim_id}-started"

    def resume(self, thread_id: str, review: dict[str, Any]) -> None:
        self.resumed.append((thread_id, review))

    def dispatch(self, dispatch_id: str, max_agents: int) -> None:
        self.dispatched = (dispatch_id, max_agents)

    def improve(self, round_id: str) -> None:
        self.improving = round_id

    def copilot(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        self.copilot_calls = [*getattr(self, "copilot_calls", []), (path, body)]
        return {"reply": "ok", "tools": [], "pending": None}

    def resume_improver(self, thread_id: str, review: dict[str, Any]) -> None:
        self.improver_reviews = [*getattr(self, "improver_reviews", []), (thread_id, review)]


@pytest.fixture
def agent_link() -> RecordingLink:
    return RecordingLink()


@pytest.fixture
def client(engine: Engine, agent_link: RecordingLink) -> Iterator[TestClient]:
    app = create_app(engine, agent_api_key=AGENT_KEY, agent_link=agent_link, secret_key=SECRET)
    with TestClient(app) as test_client:
        test_client.headers["X-API-Key"] = AGENT_KEY  # the agent's routes
        test_client.headers.update(signed_in(test_client))  # and a senior handler's
        yield test_client
