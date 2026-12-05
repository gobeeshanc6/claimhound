"""The pieces that only matter deployed: secrets, the Lambda handler and Postgres settings."""

from __future__ import annotations

import json
import os

import pytest

from claimhound.backend.db import make_engine
from claimhound.secrets import load_secrets


@pytest.fixture(autouse=True)
def own_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """load_secrets writes to os.environ directly: give each test a copy, so nothing leaks into
    later tests (a leaked runtime ARN makes the next app build an AgentCore client)."""
    monkeypatch.setattr(os, "environ", dict(os.environ))


class FakeSecrets:
    def __init__(self, values: dict) -> None:
        self.values = values
        self.asked: list[str] = []

    def get_secret_value(self, SecretId: str) -> dict:
        self.asked.append(SecretId)
        return {"SecretString": json.dumps(self.values)}


def test_secrets_are_loaded_into_the_environment(monkeypatch: pytest.MonkeyPatch):
    import boto3

    fake = FakeSecrets({"CLAIMHOUND_API_KEY": "from-the-secret", "DATABASE_URL": "postgresql://x"})
    monkeypatch.setattr(boto3, "client", lambda service: fake)
    monkeypatch.setenv("CLAIMHOUND_SECRETS", "claimhound/app")
    monkeypatch.setenv("DATABASE_URL", "already-set")
    monkeypatch.delenv("CLAIMHOUND_API_KEY", raising=False)
    load_secrets()
    assert fake.asked == ["claimhound/app"]
    assert os.environ["CLAIMHOUND_API_KEY"] == "from-the-secret"
    assert os.environ["DATABASE_URL"] == "already-set"  # an explicit setting wins


def test_the_backend_finds_the_agent_runtime_in_ssm(monkeypatch: pytest.MonkeyPatch):
    import boto3

    class FakeSSM:
        def get_parameter(self, Name: str) -> dict:
            return {
                "Parameter": {"Value": f"arn:aws:bedrock-agentcore:us-east-1:1:runtime/x ({Name})"}
            }

    clients = {"secretsmanager": FakeSecrets({}), "ssm": FakeSSM()}
    monkeypatch.setattr(boto3, "client", lambda service: clients[service])
    monkeypatch.setenv("CLAIMHOUND_SECRETS", "claimhound/app")
    monkeypatch.setenv("CLAIMHOUND_AGENT_RUNTIME_PARAMETER", "/claimhound/agent-runtime-arn")
    monkeypatch.delenv("CLAIMHOUND_AGENT_RUNTIME_ARN", raising=False)
    load_secrets()
    assert os.environ["CLAIMHOUND_AGENT_RUNTIME_ARN"].endswith("(/claimhound/agent-runtime-arn)")


def test_nothing_is_loaded_without_a_secret_name(monkeypatch: pytest.MonkeyPatch):
    import boto3

    monkeypatch.delenv("CLAIMHOUND_SECRETS", raising=False)
    monkeypatch.setattr(boto3, "client", lambda service: (_ for _ in ()).throw(AssertionError))
    load_secrets()


def test_postgres_connections_never_prepare_statements(monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy.pool import NullPool

    engine = make_engine("postgresql+psycopg://user:pw@localhost:6543/postgres")
    assert engine.dialect.name == "postgresql"
    assert not isinstance(engine.pool, NullPool)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "claimhound-backend")
    assert isinstance(make_engine("postgresql+psycopg://u:p@h/db").pool, NullPool)


def test_the_lambda_handler_serves_the_api(monkeypatch: pytest.MonkeyPatch, tmp_path):
    from claimhound.backend.seed import seed
    from claimhound.config import settings

    url = f"sqlite:///{tmp_path / 'lambda.db'}"
    seed(make_engine(url))
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("CLAIMHOUND_AGENT_RUNTIME_ARN", raising=False)
    settings.cache_clear()
    import importlib

    import claimhound.backend.lambda_handler as module

    importlib.reload(module)
    event = {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": "/api/health",
        "rawQueryString": "",
        "headers": {"host": "example.lambda-url.us-east-1.on.aws"},
        "requestContext": {
            "http": {
                "method": "GET",
                "path": "/api/health",
                "sourceIp": "1.2.3.4",
                "protocol": "HTTP/1.1",
                "userAgent": "test",
            },
            "domainName": "example.lambda-url.us-east-1.on.aws",
            "stage": "$default",
        },
        "isBase64Encoded": False,
    }
    response = module.handler(event, None)  # type: ignore[arg-type]  # no Lambda context in a test
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {"status": "ok"}
    settings.cache_clear()


@pytest.mark.parametrize("setup", [True, False])
def test_deployed_agents_leave_checkpoint_migrations_to_the_deploy(
    monkeypatch: pytest.MonkeyPatch, setup: bool
):
    import langgraph.checkpoint.postgres as postgres
    import psycopg_pool

    from claimhound.agent.checkpoints import open_checkpointer
    from claimhound.config import Settings

    class FakePool:
        def __init__(self, *args, **kwargs) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> FakePool:
            return self

        def __exit__(self, *exc) -> None:
            return None

    migrated: list[bool] = []
    monkeypatch.setattr(psycopg_pool, "ConnectionPool", FakePool)
    monkeypatch.setattr(postgres.PostgresSaver, "setup", lambda self: migrated.append(True))
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h:5432/db")
    monkeypatch.setenv("CLAIMHOUND_CHECKPOINT_SETUP", str(setup).lower())
    config = Settings()
    with open_checkpointer(config):
        pass
    assert migrated == ([True] if setup else [])
