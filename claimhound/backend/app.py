"""The HTTP API. The claim agent reaches the system of record only through these routes.

uv run uvicorn claimhound.backend.app:app --reload
"""

import secrets
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine

from claimhound.backend import service
from claimhound.backend.db import make_engine
from claimhound.backend.schemas import (
    ClaimFile,
    ClaimSummary,
    DecisionIn,
    Outcome,
    Quote,
    QuoteRequest,
)
from claimhound.config import settings
from claimhound.domain.plans import Schedule, schedule


def connection(request: Request) -> Iterator[Connection]:
    """One transaction per request: everything a request changes commits together or not at all."""
    with request.app.state.engine.begin() as conn:
        yield conn


def agent(request: Request, x_api_key: Annotated[str, Header()] = "") -> str:
    expected = request.app.state.agent_api_key
    if not expected or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="A valid agent API key is required.")
    return "agent"


Conn = Annotated[Connection, Depends(connection)]
Agent = Annotated[str, Depends(agent)]


def create_app(engine: Engine | None = None, agent_api_key: str | None = None) -> FastAPI:
    app = FastAPI(title="ClaimHound", summary="Kibble Mutual's claims system of record")
    app.state.engine = engine or make_engine(settings().database_url)
    app.state.agent_api_key = agent_api_key if agent_api_key is not None else settings().api_key

    @app.exception_handler(service.NotFound)
    async def not_found(_: Request, error: service.NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(service.Rejected)
    async def rejected(_: Request, error: service.Rejected) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/plans")
    def plans() -> Schedule:
        return schedule()

    @app.get("/api/claims")
    def claims(conn: Conn, set: str = "queue", status: str | None = None) -> list[ClaimSummary]:
        return service.list_claims(conn, set_name=set, status=status)

    @app.get("/api/claims/{claim_id}")
    def claim(conn: Conn, claim_id: str) -> ClaimFile:
        return service.claim_file(conn, claim_id)

    @app.post("/api/claims/{claim_id}/quotes")
    def quote(conn: Conn, _: Agent, claim_id: str, body: QuoteRequest) -> Quote:
        return service.quote(conn, claim_id, body.lines)

    @app.post("/api/claims/{claim_id}/decision")
    def decide(conn: Conn, who: Agent, claim_id: str, body: DecisionIn) -> Outcome:
        return service.record_decision(conn, claim_id, body, decided_by=who)

    return app


def __getattr__(
    name: str,
) -> FastAPI:  # `claimhound.backend.app:app` for uvicorn, built on first use
    if name == "app":
        return create_app()
    raise AttributeError(name)
