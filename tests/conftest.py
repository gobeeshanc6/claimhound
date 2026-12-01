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


@pytest.fixture
def engine() -> Engine:
    engine = make_engine("sqlite://")
    seed(engine)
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


@pytest.fixture
def agent_link() -> RecordingLink:
    return RecordingLink()


@pytest.fixture
def client(engine: Engine, agent_link: RecordingLink) -> Iterator[TestClient]:
    app = create_app(engine, agent_api_key=AGENT_KEY, agent_link=agent_link)
    with TestClient(app) as test_client:
        test_client.headers["X-API-Key"] = AGENT_KEY
        yield test_client
