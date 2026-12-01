"""The dispatcher: a graph that fans a batch of claims out to claim agents working in parallel.

    plan → work (one Send per claim, up to `max_agents` at once) → report

Each claim runs in its own claim-graph thread, so it is checkpointed and resumable on its own: a claim
that pauses for sign-off doesn't hold up the batch, and a handler's review later resumes just that claim.
"""

from __future__ import annotations

import contextvars
import operator
import time
import uuid
from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from claimhound.agent.client import ClaimsAPI

MAX_AGENTS = 25


class DispatchState(TypedDict):
    claim_ids: NotRequired[list[str] | None]
    results: NotRequired[Annotated[list[dict[str, Any]], operator.add]]
    summary: NotRequired[dict[str, Any]]


class ClaimTask(TypedDict):
    claim_id: str


def build_dispatcher(claim_graph: CompiledStateGraph, api: ClaimsAPI, max_steps: int = 24):
    def plan(state: DispatchState) -> dict[str, Any]:
        claim_ids = state.get("claim_ids")
        if claim_ids is None:
            claim_ids = [claim["id"] for claim in api.queue()]
        return {"claim_ids": claim_ids}

    def fan_out(state: DispatchState) -> list[Send] | str:
        claim_ids = state.get("claim_ids") or []
        return [Send("work", ClaimTask(claim_id=claim_id)) for claim_id in claim_ids] or "report"

    def work(state: ClaimTask) -> dict[str, Any]:  # each Send delivers one claim, not the batch
        return {"results": [run_claim(claim_graph, state["claim_id"], max_steps)]}

    def report(state: DispatchState) -> dict[str, Any]:
        results = state.get("results", [])
        statuses: dict[str, int] = {}
        for result in results:
            statuses[result["status"]] = statuses.get(result["status"], 0) + 1
        return {"summary": {"claims": len(results), "statuses": statuses}}

    graph = StateGraph(DispatchState)
    graph.add_node("plan", plan)
    graph.add_node("work", work)
    graph.add_node("report", report)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", fan_out, ["work", "report"])
    graph.add_edge("work", "report")
    graph.add_edge("report", END)
    return graph.compile()


def run_claim(
    claim_graph: CompiledStateGraph, claim_id: str, max_steps: int = 24
) -> dict[str, Any]:
    """Run one claim in its own thread, measuring its tokens and time.

    The claim graph runs in a fresh context: otherwise LangGraph would treat it as part of the
    dispatcher's run, checkpoint it into the dispatcher's thread and let its sign-off interrupt pause
    the whole batch.
    """
    thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
    usage = UsageMetadataCallbackHandler()
    config = RunnableConfig(
        configurable={"thread_id": thread_id}, callbacks=[usage], recursion_limit=4 * max_steps
    )
    started = time.perf_counter()
    status, steps, error = "failed", 0, None
    try:
        state = contextvars.Context().run(claim_graph.invoke, {"claim_id": claim_id}, config)
        steps = state.get("steps", 0)
        status = (
            "awaiting_sign_off"
            if "__interrupt__" in state
            else (state.get("outcome") or {}).get("status", "failed")
        )
    except Exception as failure:  # one claim failing is a result to report, not a reason to stop
        error = f"{type(failure).__name__}: {failure}"
    model_usage = usage.usage_metadata
    return {
        "claim_id": claim_id,
        "thread_id": thread_id,
        "status": status,
        "steps": steps,
        "error": error,
        "seconds": round(time.perf_counter() - started, 1),
        "tokens": {
            model: {"input": u.get("input_tokens", 0), "output": u.get("output_tokens", 0)}
            for model, u in model_usage.items()
        },
    }


def dispatch_config(max_agents: int) -> RunnableConfig:
    """`max_concurrency` caps how many claim agents work at once."""
    return RunnableConfig(max_concurrency=max(1, min(max_agents, MAX_AGENTS)), recursion_limit=100)
