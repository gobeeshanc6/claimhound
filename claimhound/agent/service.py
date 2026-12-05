"""The agent service for local development: the agent's operations behind a small FastAPI app.

    uv run uvicorn claimhound.agent.service:app --port 8090

The backend calls it to assess claims, resume paused ones after a handler's review, work the queue,
run improvement rounds and hold Copilot conversations. On AWS the same operations run on AgentCore
Runtime instead (`runtime.py`). Runs are checkpointed, so the service can restart between a claim
pausing and its review without losing anything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import BackgroundTasks, FastAPI
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.operations import AgentOperations, open_operations, run_config
from claimhound.config import settings
from claimhound.copilot.graph import SessionStore

__all__ = ["create_service", "run_config"]


class ReviewIn(BaseModel):
    action: Literal["sign_off", "send_back"]
    handler: str
    note: str = ""
    payment_id: str | None = None


class ImproverReview(BaseModel):
    approve: bool
    note: str = ""
    handler: str = ""


class CopilotMessage(BaseModel):
    text: str
    token: str
    handler: dict[str, Any]


class CopilotConfirm(BaseModel):
    confirmed: bool
    token: str


class DispatchIn(BaseModel):
    dispatch_id: str
    max_agents: int = 10


def create_service(
    graph: CompiledStateGraph | None = None,
    api: ClaimsAPI | None = None,
    improver: CompiledStateGraph | None = None,
    copilot: CompiledStateGraph | None = None,
    sessions: SessionStore | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if graph is not None and api is not None:  # given its parts, as in tests
            app.state.ops = AgentOperations(api, graph, improver, copilot, sessions)
            yield
            return
        with open_operations(settings()) as ops:
            app.state.ops = ops
            yield

    service = FastAPI(title="ClaimHound agent service", lifespan=lifespan)

    def ops() -> AgentOperations:
        return service.state.ops

    @service.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @service.post("/claims/{claim_id}/runs", status_code=202)
    def start(claim_id: str, background: BackgroundTasks) -> dict[str, str]:
        return ops().run_claim(claim_id, background.add_task)

    @service.post("/threads/{thread_id}/resume", status_code=202)
    def resume(thread_id: str, review: ReviewIn, background: BackgroundTasks) -> dict[str, str]:
        return ops().resume(thread_id, review.model_dump(), background.add_task)

    @service.post("/improvement/{round_id}", status_code=202)
    def improve(round_id: str, background: BackgroundTasks) -> dict[str, str]:
        return ops().improve(round_id, background.add_task)

    @service.post("/improvement/threads/{thread_id}/resume", status_code=202)
    def resume_improver(
        thread_id: str, review: ImproverReview, background: BackgroundTasks
    ) -> dict[str, str]:
        return ops().resume_improver(thread_id, review.model_dump(), background.add_task)

    @service.post("/copilot/threads/{thread_id}/messages")
    def copilot_message(thread_id: str, body: CopilotMessage) -> dict[str, Any]:
        return ops().copilot_message(thread_id, body.text, body.token, body.handler)

    @service.post("/copilot/threads/{thread_id}/confirm")
    def copilot_confirm(thread_id: str, body: CopilotConfirm) -> dict[str, Any]:
        return ops().copilot_confirm(thread_id, body.confirmed, body.token)

    @service.get("/copilot/threads/{thread_id}")
    def copilot_history(thread_id: str) -> dict[str, Any]:
        return ops().copilot_history(thread_id)

    @service.post("/dispatches", status_code=202)
    def dispatch(body: DispatchIn, background: BackgroundTasks) -> dict[str, str]:
        return ops().dispatch(body.dispatch_id, body.max_agents, background.add_task)

    return service


def __getattr__(name: str) -> FastAPI:  # `claimhound.agent.service:app` for uvicorn
    if name == "app":
        return create_service()
    raise AttributeError(name)
