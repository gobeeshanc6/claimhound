"""The Copilot's graph: a tool-using assistant that works the claims system on a handler's behalf.

    assistant ⇄ tools → end

It acts through the handler's own session, so it can do exactly what the handler can. Anything that
moves money or spends it (signing off a payout, starting a dispatch) pauses the conversation with
`interrupt()` until the handler confirms in the chat. Conversations are checkpointed: a handler can come
back to one later. Each handler's session token is held only for the length of a request, keyed by the
conversation's thread, and never written to a checkpoint.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Checkpointer, interrupt

from claimhound.copilot.handler_api import HandlerAPI, HandlerRefused

COPILOT = """\
You are the ClaimHound Copilot, an assistant for {name}, a {role} on Kibble Mutual's claims team. You
work the claims system for them through tools that act with their own permissions.

- Answer from the system, not from memory: look claims, decisions and evaluations up before you talk
  about them, and quote claim ids and amounts exactly as the tools give them.
- Explain the claim agent's decisions in plain words: the deciding fact and the policy clause.
- When {name} asks you to sign off a payout or work the queue, call the tool: it asks them to confirm
  before anything happens. If the system refuses, say why in a sentence.
- Be brief. A handler is busy.

What you remember about {name}:
{notes}"""

Sessions = Callable[[RunnableConfig], HandlerAPI]


class CopilotState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    handler: dict[str, Any]


class SessionStore:
    """Handlers' sessions for the conversations in progress, kept in memory only for a request."""

    def __init__(self, make: Callable[[str], HandlerAPI]) -> None:
        self._make = make
        self._tokens: dict[str, str] = {}
        self._lock = threading.Lock()

    def open(self, thread_id: str, token: str) -> None:
        with self._lock:
            self._tokens[thread_id] = token

    def close(self, thread_id: str) -> None:
        with self._lock:
            self._tokens.pop(thread_id, None)

    def __call__(self, config: RunnableConfig) -> HandlerAPI:
        thread_id = (config.get("configurable") or {}).get("thread_id", "")
        with self._lock:
            token = self._tokens.get(thread_id)
        if token is None:
            raise ToolException("This conversation has no signed-in handler. Sign in again.")
        return self._make(token)


def make_tools(sessions: Sessions) -> list[BaseTool]:
    def call(config: RunnableConfig, action: Callable[[HandlerAPI], Any]) -> Any:
        try:
            return action(sessions(config))
        except HandlerRefused as refused:
            raise ToolException(f"The claims system refused: {refused}") from None

    @tool
    def list_claims(
        config: RunnableConfig,
        status: Literal["received", "awaiting_sign_off", "approved", "declined", "referred"]
        | None = None,
    ) -> dict[str, Any]:
        """List the claims in the queue, optionally only those with one status. Always says how many."""
        claims = call(config, lambda api: api.claims(status))
        keep = (
            "id",
            "status",
            "customer_name",
            "pet_name",
            "plan_id",
            "treatment_date",
            "invoice_total",
        )
        return {
            "status": status or "any",
            "count": len(claims),
            "claims": [{key: claim[key] for key in keep} for claim in claims],
            **({"note": "No claims have that status."} if not claims else {}),
        }

    @tool
    def get_claim(claim_id: str, config: RunnableConfig) -> dict[str, Any]:
        """One claim: what happened, the decision and its reasons, the payout working, and reviews."""
        claim = call(config, lambda api: api.claim(claim_id))
        decision = claim.get("decision") or {}
        quote = decision.get("quote") or {}
        return {
            "id": claim["id"],
            "status": claim["status"],
            "pet": f"{claim['pet']['name']}, {claim['pet']['breed']} {claim['pet']['species']}",
            "customer": claim["customer"]["name"],
            "plan": claim["plan"]["name"],
            "treated": claim["treatment_date"],
            "vet_notes": claim["vet_notes"],
            "invoice_total": claim["facts"]["invoice_total"],
            "decision": {
                key: decision.get(key)
                for key in (
                    "decision",
                    "payout",
                    "reason_code",
                    "clause",
                    "rationale",
                    "decided_by",
                )
            }
            if decision
            else None,
            "payout_working": quote.get("steps"),
            "reviews": claim.get("reviews", []),
            "earlier_claims": [memory["text"] for memory in claim.get("memories", [])],
        }

    @tool
    def assess_claim(claim_id: str, config: RunnableConfig) -> str:
        """Send one waiting claim to the claim agent to assess."""
        call(config, lambda api: api.assess(claim_id))
        return f"The claim agent is assessing {claim_id}."

    @tool
    def work_the_queue(agents: int, config: RunnableConfig) -> str:
        """Have up to `agents` claim agents (1 to 25) assess every waiting claim at once.

        Asks the handler to confirm first, since it spends money on model calls."""
        agents = max(1, min(agents, 25))
        answer = interrupt(
            {
                "action": "work_the_queue",
                "agents": agents,
                "question": f"Start {agents} claim agents on every waiting claim?",
            }
        )
        if not answer.get("confirmed"):
            return "The handler did not confirm, so nothing was started."
        dispatch = call(config, lambda api: api.dispatch(agents))
        return f"Dispatch {dispatch['id']} started: {agents} agents on {dispatch['claims']} claims."

    @tool
    def sign_off_payout(claim_id: str, config: RunnableConfig, note: str = "") -> str:
        """Sign off a payout above the approval limit, so it is paid. Asks the handler to confirm first."""
        claim = call(config, lambda api: api.claim(claim_id))
        payout = (claim.get("decision") or {}).get("payout")
        answer = interrupt(
            {
                "action": "sign_off",
                "claim_id": claim_id,
                "payout": payout,
                "question": f"Sign off {claim_id} and pay ${payout}?",
            }
        )
        if not answer.get("confirmed"):
            return f"The handler did not confirm, so {claim_id} was not signed off."
        review = call(config, lambda api: api.sign_off(claim_id, note))
        return f"Signed off {claim_id}: ${review['payout']} paid ({review['payment_id']})."

    @tool
    def send_back(claim_id: str, note: str, config: RunnableConfig) -> str:
        """Send a proposed payout back to the claim agent with a note saying what to look at again."""
        call(config, lambda api: api.send_back(claim_id, note))
        return f"Sent {claim_id} back to the claim agent with the note."

    @tool
    def evaluation_results(config: RunnableConfig) -> dict[str, Any]:
        """The latest evaluation runs of the claim agent and their measures."""
        runs = call(config, lambda api: api.evals())
        latest = [
            {
                "id": run["id"],
                "set": run["set_name"],
                "model": run["model"],
                "version": run.get("config_version"),
                "metrics": run["metrics"],
            }
            for run in runs[:5]
        ]
        return {
            "runs": latest,
            **({"note": "No evaluations have been run yet."} if not latest else {}),
        }

    @tool
    def remember(note: str, config: RunnableConfig) -> str:
        """Keep a short note about how this handler likes to work, for future conversations."""
        call(config, lambda api: api.remember(note))
        return "Noted."

    return [
        list_claims,
        get_claim,
        assess_claim,
        work_the_queue,
        sign_off_payout,
        send_back,
        evaluation_results,
        remember,
    ]


def build_copilot(
    model: BaseChatModel,
    sessions: Sessions,
    *,
    checkpointer: Checkpointer = None,
    max_steps: int = 12,
) -> CompiledStateGraph:
    tools = make_tools(sessions)
    assistant_model = model.bind_tools(tools)

    def assistant(state: CopilotState, config: RunnableConfig) -> dict[str, Any]:
        handler = state.get("handler") or {}
        try:
            notes = sessions(config).notes()
        except ToolException:
            notes = []
        system = COPILOT.format(
            name=handler.get("name", "the handler"),
            role="senior handler" if handler.get("role") == "senior" else "claims handler",
            notes="\n".join(f"- {note['text']}" for note in notes) or "- nothing yet",
        )
        reply = assistant_model.invoke([SystemMessage(system), *state["messages"][-40:]])
        return {"messages": [reply]}

    def route(state: CopilotState) -> str:
        last = state["messages"][-1]
        recent = state["messages"][-2 * max_steps :]
        turns = sum(1 for m in recent if isinstance(m, AIMessage) and m.tool_calls)
        if isinstance(last, AIMessage) and last.tool_calls and turns <= max_steps:
            return "tools"
        return END

    graph = StateGraph(CopilotState)
    graph.add_node("assistant", assistant)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    graph.add_edge(START, "assistant")
    graph.add_conditional_edges("assistant", route, ["tools", END])
    graph.add_edge("tools", "assistant")
    return graph.compile(checkpointer=checkpointer)


def as_json(value: Any) -> str:
    return json.dumps(value, indent=1, default=str)


def reply_of(state: dict[str, Any]) -> dict[str, Any]:
    """What the handler sees after their message: the Copilot's words since they last spoke, the tools
    it used, and any action waiting for them to confirm."""
    messages = state.get("messages", [])
    last_human = max(
        (i for i, m in enumerate(messages) if getattr(m, "type", "") == "human"), default=-1
    )
    said, used = [], []
    for message in messages[last_human + 1 :]:
        if isinstance(message, AIMessage):
            used += [call["name"] for call in message.tool_calls]
            if isinstance(message.content, str) and message.content.strip():
                said.append(message.content.strip())
    pending = state.get("__interrupt__")
    return {
        "reply": "\n\n".join(said),
        "tools": used,
        "pending": pending[0].value if pending else None,
    }


def history_of(state: dict[str, Any]) -> list[dict[str, str]]:
    """The conversation so far, as the handler saw it."""
    turns = []
    for message in state.get("messages", []):
        if getattr(message, "type", "") == "human":
            turns.append({"role": "handler", "text": str(message.content)})
        elif (
            isinstance(message, AIMessage)
            and isinstance(message.content, str)
            and message.content.strip()
        ):
            turns.append({"role": "copilot", "text": message.content.strip()})
    return turns
