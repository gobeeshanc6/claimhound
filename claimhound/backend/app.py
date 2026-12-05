"""The HTTP API. The claim agent reaches the system of record only through these routes.

uv run uvicorn claimhound.backend.app:app --port 8010 --reload
"""

import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import Connection, Engine, select

from claimhound.backend import auth, db, dispatches, evals, improvement, service
from claimhound.backend.agent_link import AgentCoreLink, AgentLink, HTTPAgentLink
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


def _is_agent(request: Request, key: str) -> bool:
    expected = request.app.state.agent_api_key
    return bool(expected) and secrets.compare_digest(key, expected)


def _bearer(authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    return token if scheme.lower() == "bearer" else ""


def agent(
    request: Request,
    x_api_key: Annotated[str, Header()] = "",
    authorization: Annotated[str, Header()] = "",
) -> str:
    """The claim agent: the only caller allowed to quote, decide and keep memories.

    Its key comes as X-API-Key, or as a bearer token, which is how the AgentCore Gateway sends it.
    """
    if not (_is_agent(request, x_api_key) or _is_agent(request, _bearer(authorization))):
        raise HTTPException(status_code=401, detail="A valid agent API key is required.")
    return "agent"


def handler(request: Request, authorization: Annotated[str, Header()] = "") -> auth.Handler:
    """A signed-in claims handler."""
    try:
        return auth.handler_from_token(_bearer(authorization), request.app.state.secret)
    except auth.AuthError as error:
        raise HTTPException(status_code=401, detail=str(error)) from None


def senior(who: Annotated[auth.Handler, Depends(handler)]) -> auth.Handler:
    """A senior handler: only they can sign off payouts above the approval limit."""
    if not who.can_sign_off:
        raise HTTPException(
            status_code=403, detail="Only senior handlers can sign off payouts above the limit."
        )
    return who


def reader(
    request: Request,
    x_api_key: Annotated[str, Header()] = "",
    authorization: Annotated[str, Header()] = "",
) -> str:
    """Claim data is for the agent and signed-in handlers only: it holds customers' details."""
    if _is_agent(request, x_api_key) or _is_agent(request, _bearer(authorization)):
        return "agent"
    return handler(request, authorization).name


DASHBOARD = Path(__file__).resolve().parents[2] / "dashboard" / "dist"

Conn = Annotated[Connection, Depends(connection)]
Agent = Annotated[str, Depends(agent)]
Handler = Annotated[auth.Handler, Depends(handler)]
Senior = Annotated[auth.Handler, Depends(senior)]
Reader = Annotated[str, Depends(reader)]


AuthHeader = Annotated[str, Header(alias="Authorization")]


class CopilotText(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class CopilotAnswer(BaseModel):
    confirmed: bool


def _copilot(
    request: Request, who: auth.Handler, thread_id: str, path: str, body: dict[str, Any] | None
) -> dict[str, Any]:
    """Hand a handler's Copilot request to the agent service: only for the handler's own threads."""
    if not thread_id.startswith(f"copilot-{who.id}-"):
        raise HTTPException(status_code=404, detail="No such conversation.")
    link: AgentLink | None = request.app.state.agent_link
    if link is None:
        raise HTTPException(status_code=503, detail="The agent service is not configured.")
    return link.copilot(path, body)


class Note(BaseModel):
    text: str = Field(min_length=3, max_length=400)


class ReviewBody(BaseModel):
    note: str = ""


class DispatchRequest(BaseModel):
    max_agents: int = 10


def create_app(
    engine: Engine | None = None,
    agent_api_key: str | None = None,
    agent_link: AgentLink | None = None,
    link_agent: bool = True,
    judge: Judge | None = None,
    secret_key: str | None = None,
) -> FastAPI:
    app = FastAPI(title="ClaimHound", summary="Kibble Mutual's claims system of record")
    app.state.engine = engine or make_engine(settings().database_url)
    app.state.agent_api_key = agent_api_key if agent_api_key is not None else settings().api_key
    if agent_link is None and link_agent:
        if settings().agent_runtime_arn:
            agent_link = AgentCoreLink(settings().agent_runtime_arn)
        elif settings().agent_service_url:
            agent_link = HTTPAgentLink(settings().agent_service_url)
    app.state.agent_link = agent_link
    app.state.judge = judge
    app.state.secret = secret_key or settings().secret_key or secrets.token_hex(32)

    @app.exception_handler(service.NotFound)
    async def not_found(_: Request, error: service.NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(service.Rejected)
    async def rejected(_: Request, error: service.Rejected) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(auth.AuthError)
    async def unauthorised(_: Request, error: auth.AuthError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": str(error)})

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/auth/sign-in")
    def sign_in(conn: Conn, request: Request, body: auth.SignIn) -> auth.Session:
        return auth.sign_in(conn, body, request.app.state.secret)

    @app.get("/api/auth/me")
    def me(who: Handler) -> auth.Handler:
        return who

    @app.get("/api/me/notes")
    def my_notes(conn: Conn, who: Handler) -> list[Note]:
        rows = conn.execute(
            select(db.handler_notes)
            .where(db.handler_notes.c.handler_id == who.id)
            .order_by(db.handler_notes.c.id)
        )
        return [Note(text=row.text) for row in rows]

    @app.post("/api/me/notes")
    def add_note(conn: Conn, who: Handler, body: Note) -> Note:
        conn.execute(db.handler_notes.insert().values(handler_id=who.id, text=body.text))
        return body

    @app.post("/api/copilot/threads")
    def new_conversation(who: Handler) -> dict[str, str]:
        return {"thread_id": f"copilot-{who.id}-{secrets.token_hex(4)}"}

    @app.get("/api/copilot/threads/{thread_id}")
    def conversation(request: Request, who: Handler, thread_id: str) -> dict[str, Any]:
        return _copilot(request, who, thread_id, f"threads/{thread_id}", None)

    @app.post("/api/copilot/threads/{thread_id}/messages")
    def talk(
        request: Request, who: Handler, authorization: AuthHeader, thread_id: str, body: CopilotText
    ) -> dict[str, Any]:
        return _copilot(
            request,
            who,
            thread_id,
            f"threads/{thread_id}/messages",
            {
                "text": body.text,
                "token": _bearer(authorization),
                "handler": who.model_dump(include={"name", "role"}),
            },
        )

    @app.post("/api/copilot/threads/{thread_id}/confirm")
    def confirm(
        request: Request,
        who: Handler,
        authorization: AuthHeader,
        thread_id: str,
        body: CopilotAnswer,
    ) -> dict[str, Any]:
        return _copilot(
            request,
            who,
            thread_id,
            f"threads/{thread_id}/confirm",
            {"confirmed": body.confirmed, "token": _bearer(authorization)},
        )

    @app.get("/api/plans")
    def plans(_: Reader) -> Schedule:
        return schedule()

    @app.get("/api/claims")
    def claims(
        conn: Conn, _: Reader, set: str = "queue", status: str | None = None
    ) -> list[ClaimSummary]:
        return service.list_claims(conn, set_name=set, status=status)

    @app.get("/api/claims/{claim_id}", operation_id="getClaim", tags=["agent"])
    def claim(conn: Conn, _: Reader, claim_id: str) -> ClaimFile:
        """The claim file: invoice, vet notes, owner's statement, clinical history, policy and plan,
        and facts worked out in code."""
        return service.claim_file(conn, claim_id)

    @app.get("/api/customers/{customer_id}/memories", operation_id="recallCustomer", tags=["agent"])
    def customer_memories(conn: Conn, _: Agent, customer_id: str) -> list[Memory]:
        """What is remembered about a customer's earlier claims, oldest first."""
        return service.memories(conn, customer_id)

    @app.post(
        "/api/customers/{customer_id}/memories", operation_id="rememberCustomer", tags=["agent"]
    )
    def remember(conn: Conn, _: Agent, customer_id: str, body: MemoryIn) -> Memory:
        """Keep a one-line note about a decided claim in the customer's memory."""
        return service.remember(conn, customer_id, body)

    @app.post("/api/claims/{claim_id}/quotes", operation_id="quotePayout", tags=["agent"])
    def quote(conn: Conn, _: Agent, claim_id: str, body: QuoteRequest) -> Quote:
        """Classify every invoice line and get the payout the payout engine works out."""
        return service.quote(conn, claim_id, body.lines)

    @app.post("/api/claims/{claim_id}/decision", operation_id="recordDecision", tags=["agent"])
    def decide(conn: Conn, who: Agent, claim_id: str, body: DecisionIn) -> Outcome:
        """Record a decision on a claim: a decline, a referral, or an approval within the approval
        limit, which is paid at once. Approvals above the limit must use requestSignOff instead."""
        return service.record_decision(conn, claim_id, body, decided_by=who)

    @app.post(
        "/api/claims/{claim_id}/sign-off-requests", operation_id="requestSignOff", tags=["agent"]
    )
    def request_sign_off(conn: Conn, who: Agent, claim_id: str, body: DecisionIn) -> Outcome:
        """Record an approval above the approval limit. It is not paid: it waits for a senior
        claims handler to sign it off or send it back."""
        return service.record_decision(conn, claim_id, body, decided_by=who, sign_off_request=True)

    @app.post("/api/claims/{claim_id}/assess", status_code=202)
    def assess(request: Request, conn: Conn, _: Handler, claim_id: str) -> dict[str, str]:
        claim = service.claim_file(conn, claim_id)
        if claim.status != "received":
            raise service.Rejected(f"{claim_id} is not waiting to be assessed ({claim.status}).")
        link: AgentLink | None = request.app.state.agent_link
        if link is None:
            raise HTTPException(status_code=503, detail="The agent service is not configured.")
        return {"claim_id": claim_id, "thread_id": link.start(claim_id)}

    @app.post("/api/claims/{claim_id}/sign-off")
    def sign_off(
        request: Request, who: Senior, claim_id: str, body: ReviewBody, background: BackgroundTasks
    ) -> ReviewOutcome:
        review = ReviewIn(handler=who.name, note=body.note)
        with request.app.state.engine.begin() as conn:  # committed before the agent hears of it
            outcome = service.sign_off(conn, claim_id, review)
        _resume_agent(request, background, outcome, review)
        return outcome

    @app.post("/api/claims/{claim_id}/send-back")
    def send_back(
        request: Request, who: Handler, claim_id: str, body: ReviewBody, background: BackgroundTasks
    ) -> ReviewOutcome:
        review = ReviewIn(handler=who.name, note=body.note)
        with request.app.state.engine.begin() as conn:
            outcome = service.send_back(conn, claim_id, review)
        _resume_agent(request, background, outcome, review)
        return outcome

    @app.get("/api/dispatches")
    def recent_dispatches(conn: Conn, _: Reader) -> list[dispatches.Dispatch]:
        return dispatches.recent(conn)

    @app.post("/api/dispatches", status_code=202)
    def dispatch(request: Request, who: Handler, body: DispatchRequest) -> dispatches.Dispatch:
        link: AgentLink | None = request.app.state.agent_link
        if link is None:
            raise HTTPException(status_code=503, detail="The agent service is not configured.")
        with request.app.state.engine.begin() as conn:
            started = dispatches.start(
                conn, dispatches.DispatchIn(requested_by=who.name, max_agents=body.max_agents)
            )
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

    @app.get("/api/config")
    def current_config(conn: Conn, _: Reader) -> improvement.AgentConfig:
        return improvement.current(conn)

    @app.get("/api/config/versions")
    def config_versions(conn: Conn, _: Reader) -> list[improvement.AgentConfig]:
        return improvement.versions(conn)

    @app.get("/api/config/versions/{number}")
    def config_version(conn: Conn, _: Reader, number: int) -> improvement.AgentConfig:
        return improvement.version(conn, number)

    @app.get("/api/improvement/rounds")
    def improvement_rounds(conn: Conn, _: Reader) -> list[improvement.Round]:
        return improvement.rounds(conn)

    @app.post("/api/improvement/rounds", status_code=202)
    def start_round(request: Request, who: Senior) -> improvement.Round:
        link: AgentLink | None = request.app.state.agent_link
        if link is None:
            raise HTTPException(status_code=503, detail="The agent service is not configured.")
        with request.app.state.engine.begin() as conn:
            started = improvement.start_round(conn, who.name)
        try:
            link.improve(started.id)
        except Exception as error:
            with request.app.state.engine.begin() as conn:
                improvement.finish_round(conn, started.id, "failed", {"error": str(error)})
            raise HTTPException(
                status_code=503, detail="The agent service did not respond."
            ) from None
        return started

    @app.post("/api/improvement/rounds/{round_id}/thread")
    def attach_thread(conn: Conn, _: Agent, round_id: str, body: ThreadIn) -> dict[str, str]:
        improvement.attach_thread(conn, round_id, body.thread_id)
        return {"round_id": round_id, "thread_id": body.thread_id}

    @app.post("/api/improvement/rounds/{round_id}/proposal")
    def propose(
        conn: Conn, _: Agent, round_id: str, body: improvement.ProposalIn
    ) -> improvement.AgentConfig:
        return improvement.propose(conn, round_id, body)

    @app.post("/api/improvement/rounds/{round_id}/review")
    def review_proposal(
        request: Request,
        who: Senior,
        round_id: str,
        body: improvement.ReviewIn,
        background: BackgroundTasks,
    ) -> improvement.Round:
        with request.app.state.engine.begin() as conn:
            reviewed = improvement.review(conn, round_id, body, who.name)
        link: AgentLink | None = request.app.state.agent_link
        if link is not None and reviewed.thread_id:
            background.add_task(
                link.resume_improver,
                reviewed.thread_id,
                {"approve": body.approve, "note": body.note, "handler": who.name},
            )
        return reviewed

    @app.post("/api/improvement/rounds/{round_id}/settle")
    def settle_round(
        conn: Conn, _: Agent, round_id: str, body: improvement.SettleIn
    ) -> improvement.Round:
        return improvement.settle(conn, round_id, body)

    @app.post("/api/improvement/rounds/{round_id}/finish")
    def finish_round(conn: Conn, _: Agent, round_id: str, body: RoundFinish) -> improvement.Round:
        return improvement.finish_round(conn, round_id, body.outcome, body.verdict)

    @app.get("/api/evals")
    def eval_runs(conn: Conn, _: Reader) -> list[evals.EvalRun]:
        return evals.runs(conn)

    @app.get("/api/evals/{run_id}")
    def eval_run(conn: Conn, _: Reader, run_id: str) -> evals.EvalRun:
        return evals.detail(conn, run_id)

    @app.post("/api/evals")
    def start_eval(conn: Conn, _: Agent, body: EvalStart) -> evals.EvalStarted:
        return evals.start(conn, body.set, body.model, body.limit, body.version)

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
    version: int | None = None  # the agent configuration evaluated; the current one by default


class ThreadIn(BaseModel):
    thread_id: str


class RoundFinish(BaseModel):
    outcome: Literal["rejected", "failed"]
    verdict: dict[str, Any] | None = None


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
