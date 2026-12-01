"""The HTTP API. The claim agent reaches the system of record only through these routes.

uv run uvicorn claimhound.backend.app:app --port 8010 --reload
"""

import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import Connection, Engine

from claimhound.backend import dispatches, evals, service
from claimhound.backend.agent_link import AgentLink, HTTPAgentLink
from claimhound.backend.db import make_engine
from claimhound.backend.schemas import (
    ClaimFile,
    ClaimSummary,
    DecisionIn,
    Memory,
    MemoryIn,
    Outcome,
    Quote,
    QuoteRequest,
    ReviewIn,
    ReviewOutcome,
)
from claimhound.config import settings
from claimhound.domain.plans import Schedule, schedule
from claimhound.evals.judge import Judge, make_judge
from claimhound.llm import chat_model


def connection(request: Request) -> Iterator[Connection]:
    """One transaction per request: everything a request changes commits together or not at all."""
    with request.app.state.engine.begin() as conn:
        yield conn


def agent(request: Request, x_api_key: Annotated[str, Header()] = "") -> str:
    expected = request.app.state.agent_api_key
    if not expected or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="A valid agent API key is required.")
    return "agent"


DASHBOARD = Path(__file__).resolve().parents[2] / "dashboard" / "dist"

Conn = Annotated[Connection, Depends(connection)]
Agent = Annotated[str, Depends(agent)]


def create_app(
    engine: Engine | None = None,
    agent_api_key: str | None = None,
    agent_link: AgentLink | None = None,
    link_agent: bool = True,
    judge: Judge | None = None,
) -> FastAPI:
    app = FastAPI(title="ClaimHound", summary="Kibble Mutual's claims system of record")
    app.state.engine = engine or make_engine(settings().database_url)
    app.state.agent_api_key = agent_api_key if agent_api_key is not None else settings().api_key
    if agent_link is None and link_agent and settings().agent_service_url:
        agent_link = HTTPAgentLink(settings().agent_service_url)
    app.state.agent_link = agent_link
    app.state.judge = judge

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

    @app.get("/api/customers/{customer_id}/memories")
    def customer_memories(conn: Conn, _: Agent, customer_id: str) -> list[Memory]:
        return service.memories(conn, customer_id)

    @app.post("/api/customers/{customer_id}/memories")
    def remember(conn: Conn, _: Agent, customer_id: str, body: MemoryIn) -> Memory:
        return service.remember(conn, customer_id, body)

    @app.post("/api/claims/{claim_id}/quotes")
    def quote(conn: Conn, _: Agent, claim_id: str, body: QuoteRequest) -> Quote:
        return service.quote(conn, claim_id, body.lines)

    @app.post("/api/claims/{claim_id}/decision")
    def decide(conn: Conn, who: Agent, claim_id: str, body: DecisionIn) -> Outcome:
        return service.record_decision(conn, claim_id, body, decided_by=who)

    @app.post("/api/claims/{claim_id}/assess", status_code=202)
    def assess(request: Request, conn: Conn, claim_id: str) -> dict[str, str]:
        claim = service.claim_file(conn, claim_id)
        if claim.status != "received":
            raise service.Rejected(f"{claim_id} is not waiting to be assessed ({claim.status}).")
        link: AgentLink | None = request.app.state.agent_link
        if link is None:
            raise HTTPException(status_code=503, detail="The agent service is not configured.")
        return {"claim_id": claim_id, "thread_id": link.start(claim_id)}

    @app.post("/api/claims/{claim_id}/sign-off")
    def sign_off(
        request: Request, claim_id: str, body: ReviewIn, background: BackgroundTasks
    ) -> ReviewOutcome:
        with request.app.state.engine.begin() as conn:  # committed before the agent hears of it
            outcome = service.sign_off(conn, claim_id, body)
        _resume_agent(request, background, outcome, body)
        return outcome

    @app.post("/api/claims/{claim_id}/send-back")
    def send_back(
        request: Request, claim_id: str, body: ReviewIn, background: BackgroundTasks
    ) -> ReviewOutcome:
        with request.app.state.engine.begin() as conn:
            outcome = service.send_back(conn, claim_id, body)
        _resume_agent(request, background, outcome, body)
        return outcome

    @app.get("/api/dispatches")
    def recent_dispatches(conn: Conn) -> list[dispatches.Dispatch]:
        return dispatches.recent(conn)

    @app.post("/api/dispatches", status_code=202)
    def dispatch(request: Request, body: dispatches.DispatchIn) -> dispatches.Dispatch:
        link: AgentLink | None = request.app.state.agent_link
        if link is None:
            raise HTTPException(status_code=503, detail="The agent service is not configured.")
        with request.app.state.engine.begin() as conn:
            started = dispatches.start(conn, body)
        try:
            link.dispatch(started.id, started.max_agents)
        except Exception as error:  # the agent service is down: don't leave a dispatch "running"
            with request.app.state.engine.begin() as conn:
                dispatches.abandon(conn, started.id, f"The agent service did not respond: {error}")
            raise HTTPException(
                status_code=503, detail="The agent service did not respond."
            ) from None
        return started

    @app.post("/api/dispatches/{dispatch_id}/finish")
    def finish_dispatch(
        conn: Conn, _: Agent, dispatch_id: str, body: dispatches.DispatchFinish
    ) -> dispatches.Dispatch:
        return dispatches.finish(conn, dispatch_id, body)

    @app.get("/api/evals")
    def eval_runs(conn: Conn) -> list[evals.EvalRun]:
        return evals.runs(conn)

    @app.get("/api/evals/{run_id}")
    def eval_run(conn: Conn, run_id: str) -> evals.EvalRun:
        return evals.detail(conn, run_id)

    @app.post("/api/evals")
    def start_eval(conn: Conn, _: Agent, body: EvalStart) -> evals.EvalStarted:
        return evals.start(conn, body.set, body.model, body.limit)

    @app.post("/api/evals/{run_id}/finish")
    def finish_eval(
        conn: Conn, _: Agent, request: Request, run_id: str, body: EvalFinish
    ) -> evals.EvalRun:
        return evals.finish(conn, run_id, body.claims, _judge(request))

    @app.post("/api/evals/{run_id}/regrade")
    def regrade_eval(conn: Conn, _: Agent, request: Request, run_id: str) -> evals.EvalRun:
        return evals.regrade(conn, run_id, _judge(request))

    if DASHBOARD.is_dir():  # the built dashboard, served beside the API
        app.mount("/", StaticFiles(directory=DASHBOARD, html=True), name="dashboard")
    return app


class EvalStart(BaseModel):
    set: Literal["eval", "held_out"]
    model: str
    limit: int | None = None  # the first N claims of the set, for a quick check


class EvalFinish(BaseModel):
    claims: list[evals.ClaimTelemetry]


def _judge(request: Request) -> Judge | None:
    """The LLM judge, built on first use, or none when no model key is configured."""
    if request.app.state.judge is None and settings().openrouter_api_key:
        request.app.state.judge = make_judge(
            chat_model(settings(), settings().judge_model, max_tokens=800)
        )
    return request.app.state.judge


def _resume_agent(
    request: Request, background: BackgroundTasks, outcome: ReviewOutcome, review: ReviewIn
) -> None:
    link: AgentLink | None = request.app.state.agent_link
    if link is not None and outcome.thread_id:
        background.add_task(
            link.resume,
            outcome.thread_id,
            {
                "action": outcome.action,
                "handler": review.handler,
                "note": review.note,
                "payment_id": outcome.payment_id,
            },
        )


def __getattr__(
    name: str,
) -> FastAPI:  # `claimhound.backend.app:app` for uvicorn, built on first use
    if name == "app":
        return create_app()
    raise AttributeError(name)
