"""The agent service: runs the claim graph and resumes paused claims when a handler reviews them.

    uv run uvicorn claimhound.agent.service:app --port 8090

The backend calls /threads/{id}/resume after a sign-off or send-back. Runs are checkpointed, so the
service can restart between a claim pausing and its review without losing anything.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import BackgroundTasks, FastAPI
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel

from claimhound.agent.checkpoints import open_checkpointer
from claimhound.agent.client import ClaimsAPI
from claimhound.agent.dispatcher import build_dispatcher, dispatch_config
from claimhound.agent.graph import build_claim_graph
from claimhound.config import settings
from claimhound.llm import chat_model

log = logging.getLogger(__name__)


class ReviewIn(BaseModel):
    action: Literal["sign_off", "send_back"]
    handler: str
    note: str = ""
    payment_id: str | None = None


class RunStarted(BaseModel):
    claim_id: str
    thread_id: str


def run_config(thread_id: str) -> RunnableConfig:
    return RunnableConfig(
        configurable={"thread_id": thread_id},
        recursion_limit=4 * settings().agent_max_steps,
    )


class DispatchIn(BaseModel):
    dispatch_id: str
    max_agents: int = 10


def create_service(
    graph: CompiledStateGraph | None = None, api: ClaimsAPI | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if graph is not None and api is not None:
            app.state.graph, app.state.api = graph, api
            yield
            return
        config = settings()
        with open_checkpointer(config) as saver:
            app.state.api = ClaimsAPI.from_settings(config)
            app.state.graph = build_claim_graph(
                chat_model(config),
                app.state.api,
                max_steps=config.agent_max_steps,
                checkpointer=saver,
            )
            yield

    service = FastAPI(title="ClaimHound agent service", lifespan=lifespan)

    @service.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @service.post("/claims/{claim_id}/runs", status_code=202)
    def start(claim_id: str, background: BackgroundTasks) -> RunStarted:
        thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
        background.add_task(_invoke, service.state.graph, {"claim_id": claim_id}, thread_id)
        return RunStarted(claim_id=claim_id, thread_id=thread_id)

    @service.post("/threads/{thread_id}/resume", status_code=202)
    def resume(thread_id: str, review: ReviewIn, background: BackgroundTasks) -> dict[str, str]:
        background.add_task(
            _invoke, service.state.graph, Command(resume=review.model_dump()), thread_id
        )
        return {"thread_id": thread_id, "status": "resuming"}

    @service.post("/dispatches", status_code=202)
    def dispatch(body: DispatchIn, background: BackgroundTasks) -> dict[str, str]:
        background.add_task(_dispatch, service.state.graph, service.state.api, body)
        return {"dispatch_id": body.dispatch_id, "status": "working"}

    return service


def _dispatch(graph: CompiledStateGraph, api: ClaimsAPI, body: DispatchIn) -> None:
    summary: dict[str, Any]
    try:
        dispatcher = build_dispatcher(graph, api, settings().agent_max_steps)
        state = dispatcher.invoke({}, dispatch_config(body.max_agents))
        summary = {**state["summary"], "results": state.get("results", [])}
    except Exception as failure:
        log.exception("Dispatch %s failed", body.dispatch_id)
        summary = {"error": f"{type(failure).__name__}: {failure}"}
    api.finish_dispatch(body.dispatch_id, summary)


def _invoke(graph: CompiledStateGraph, payload: Any, thread_id: str) -> None:
    try:
        graph.invoke(payload, run_config(thread_id))
    except Exception:  # a failed run leaves the claim as it was, for a retry or a handler
        log.exception("Claim graph failed on thread %s", thread_id)


def __getattr__(name: str) -> FastAPI:  # `claimhound.agent.service:app` for uvicorn
    if name == "app":
        return create_service()
    raise AttributeError(name)
