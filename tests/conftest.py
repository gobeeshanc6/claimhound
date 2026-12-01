from __future__ import annotations

from collections.abc import Iterator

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


@pytest.fixture
def client(engine: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(engine, agent_api_key=AGENT_KEY)) as test_client:
        test_client.headers["X-API-Key"] = AGENT_KEY
        yield test_client
