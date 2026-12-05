"""Everything the agent service does, in one place, whatever hosts it.

Locally a FastAPI app hosts it (`service.py`); on AWS, AgentCore Runtime does (`runtime.py`), through a
single `/invocations` entrypoint that names an action. Both hand long work (assessing a claim, working
the queue, an improvement round) to `spawn`, which runs it in the background: FastAPI's background
tasks locally, threads registered with AgentCore on AWS so the session stays alive until they finish.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from claimhound.agent.checkpoints import open_checkpointer
from claimhound.agent.client import ClaimsAPI
from claimhound.agent.dispatcher import build_dispatcher, dispatch_config
from claimhound.agent.graph import claim_graph_for
from claimhound.config import Settings, settings
from claimhound.copilot.graph import SessionStore, build_copilot, history_of, reply_of
from claimhound.copilot.handler_api import HandlerAPI
from claimhound.improver.graph import improver_for
from claimhound.llm import chat_model

log = logging.getLogger(__name__)

# Runs work in the background: spawn(function, *arguments)
Spawn = Callable[..., Any]


def run_config(thread_id: str) -> RunnableConfig:
    return RunnableConfig(
        configurable={"thread_id": thread_id},
        recursion_limit=4 * settings().agent_max_steps,
    )


@dataclass
class AgentOperations:
    api: ClaimsAPI
    graph: CompiledStateGraph
    improver: CompiledStateGraph | None = None
    copilot: CompiledStateGraph | None = None
    sessions: SessionStore | None = None

    def run_claim(self, claim_id: str, spawn: Spawn) -> dict[str, str]:
        thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
        spawn(_invoke, self.graph, {"claim_id": claim_id}, thread_id)
        return {"claim_id": claim_id, "thread_id": thread_id}

    def resume(self, thread_id: str, review: dict[str, Any], spawn: Spawn) -> dict[str, str]:
        spawn(_invoke, self.graph, Command(resume=review), thread_id)
        return {"thread_id": thread_id, "status": "resuming"}

    def dispatch(self, dispatch_id: str, max_agents: int, spawn: Spawn) -> dict[str, str]:
        spawn(_dispatch, self.graph, self.api, dispatch_id, max_agents)
        return {"dispatch_id": dispatch_id, "status": "working"}

    def improve(self, round_id: str, spawn: Spawn) -> dict[str, str]:
        assert self.improver is not None, "This service has no improver."
        thread_id = f"{round_id}-{uuid.uuid4().hex[:8]}"
        self.api.attach_round_thread(round_id, thread_id)
        spawn(_invoke, self.improver, {"round_id": round_id}, thread_id)
        return {"round_id": round_id, "thread_id": thread_id}

    def resume_improver(
        self, thread_id: str, review: dict[str, Any], spawn: Spawn
    ) -> dict[str, str]:
        assert self.improver is not None, "This service has no improver."
        spawn(_invoke, self.improver, Command(resume=review), thread_id)
        return {"thread_id": thread_id, "status": "resuming"}

    def copilot_message(
        self, thread_id: str, text: str, token: str, handler: dict[str, Any]
    ) -> dict[str, Any]:
        return self._converse(
            thread_id, token, {"messages": [HumanMessage(text)], "handler": handler}
        )

    def copilot_confirm(self, thread_id: str, confirmed: bool, token: str) -> dict[str, Any]:
        return self._converse(thread_id, token, Command(resume={"confirmed": confirmed}))

    def copilot_history(self, thread_id: str) -> dict[str, Any]:
        assert self.copilot is not None, "This service has no Copilot."
        snapshot = self.copilot.get_state(run_config(thread_id))
        pending = [task.interrupts[0].value for task in snapshot.tasks if task.interrupts]
        return {"turns": history_of(snapshot.values), "pending": pending[0] if pending else None}

    def handle(self, payload: dict[str, Any], spawn: Spawn) -> dict[str, Any]:
        """One request to the agent service, naming its action: AgentCore Runtime's entrypoint."""
        action = payload.get("action")
        try:
            match action:
                case "run_claim":
                    return self.run_claim(payload["claim_id"], spawn)
                case "resume":
                    return self.resume(payload["thread_id"], payload["review"], spawn)
                case "dispatch":
                    return self.dispatch(payload["dispatch_id"], int(payload["max_agents"]), spawn)
                case "improve":
                    return self.improve(payload["round_id"], spawn)
                case "resume_improver":
                    return self.resume_improver(payload["thread_id"], payload["review"], spawn)
                case "copilot_message":
                    return self.copilot_message(
                        payload["thread_id"], payload["text"], payload["token"], payload["handler"]
                    )
                case "copilot_confirm":
                    return self.copilot_confirm(
                        payload["thread_id"], bool(payload["confirmed"]), payload["token"]
                    )
                case "copilot_history":
                    return self.copilot_history(payload["thread_id"])
                case "health":
                    return {"status": "ok"}
        except KeyError as missing:
            return {"error": f"{action} needs {missing}"}
        return {"error": f"Unknown action {action!r}"}

    def _converse(self, thread_id: str, token: str, payload: Any) -> dict[str, Any]:
        """One turn of a Copilot conversation, with the handler's session open only for the turn."""
        assert self.copilot is not None and self.sessions is not None, (
            "This service has no Copilot."
        )
        self.sessions.open(thread_id, token)
        try:
            return reply_of(self.copilot.invoke(payload, run_config(thread_id)))
        finally:
            self.sessions.close(thread_id)


@contextmanager
def open_operations(config: Settings) -> Iterator[AgentOperations]:
    """The agent service's graphs, sharing one checkpointer, for as long as the service runs."""
    with open_checkpointer(config) as saver:
        api = claims_api_for(config)
        sessions = SessionStore(lambda token: HandlerAPI.at(config.api_url, token))
        yield AgentOperations(
            api=api,
            graph=claim_graph_for(config, api, saver),
            improver=improver_for(config, api, saver),
            copilot=build_copilot(
                chat_model(config, config.copilot_model), sessions, checkpointer=saver
            ),
            sessions=sessions,
        )


def claims_api_for(config: Settings) -> ClaimsAPI:
    """The backend as the agent reaches it: through the AgentCore Gateway when one is configured."""
    direct = ClaimsAPI.from_settings(config)
    if not config.gateway_url:
        return direct
    from claimhound.agent.gateway import GatewayClaimsAPI, gateway_client

    return GatewayClaimsAPI(
        direct, gateway_client(config.gateway_url, config.aws_region), config.gateway_target
    )


def _dispatch(graph: CompiledStateGraph, api: ClaimsAPI, dispatch_id: str, max_agents: int) -> None:
    summary: dict[str, Any]
    try:
        dispatcher = build_dispatcher(graph, api, settings().agent_max_steps)
        state = dispatcher.invoke({}, dispatch_config(max_agents))
        summary = {**state["summary"], "results": state.get("results", [])}
    except Exception as failure:
        log.exception("Dispatch %s failed", dispatch_id)
        summary = {"error": f"{type(failure).__name__}: {failure}"}
    api.finish_dispatch(dispatch_id, summary)


def _invoke(graph: CompiledStateGraph, payload: Any, thread_id: str) -> None:
    try:
        graph.invoke(payload, run_config(thread_id))
    except Exception:  # a failed run leaves the claim as it was, for a retry or a handler
        log.exception("Graph failed on thread %s", thread_id)
