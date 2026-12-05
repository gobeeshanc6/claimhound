"""The claim graph: load the file, investigate with tools, decide, check the decision in code, record.

load → investigate ⇄ tools → decide → check → record
            ↑______________________|________|   (a decision that fails a check, or that the
                                                 backend rejects, goes back with the reason)
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Checkpointer, interrupt
from pydantic import BaseModel, Field

from claimhound.agent import prompts
from claimhound.agent.client import BackendRejected, ClaimsAPI
from claimhound.agent.screen import Screen, make_screen, referral_for
from claimhound.agent.tools import make_tools
from claimhound.config import Settings
from claimhound.context.client import ContextClient, default_context
from claimhound.domain.decisions import Decision, reason_problems
from claimhound.llm import chat_model

log = logging.getLogger(__name__)


class ClaimDecision(BaseModel):
    """The assessor's decision. The rationale comes first so the decision follows from it."""

    rationale: str = Field(description="Why, in two to four sentences a customer could follow.")
    decision: Decision
    reason_code: str = Field(
        description="A reason code from the handbook's table for this decision."
    )
    clause: str = Field(description="The policy wording clause the decision rests on, e.g. '6.1'.")
    quote_id: str | None = Field(default=None, description="For an approval: the quote it pays.")


class ClaimState(TypedDict):
    claim_id: str
    claim: NotRequired[dict[str, Any]]
    messages: Annotated[list[AnyMessage], add_messages]
    steps: NotRequired[int]
    attempts: NotRequired[int]
    proposal: NotRequired[dict[str, Any] | None]
    screening: NotRequired[dict[str, Any]]
    outcome: NotRequired[dict[str, Any] | None]


def build_claim_graph(
    model: BaseChatModel,
    api: ClaimsAPI,
    *,
    max_steps: int = 24,
    max_attempts: int = 3,
    checkpointer: Checkpointer = None,
    context: ContextClient | None = None,
    screen: Screen | None = None,
    instructions: str = prompts.ASSESSOR,
) -> CompiledStateGraph:
    """The claim graph. `screen` checks the claim's documents for injected instructions first;
    production graphs always have one (see `claim_graph_for`)."""
    tools = make_tools(api, context or default_context())
    investigator = model.bind_tools(tools)
    decider = model.with_structured_output(ClaimDecision)

    def load(state: ClaimState) -> dict[str, Any]:
        claim = api.claim(state["claim_id"])
        return {
            "claim": claim,
            "messages": [HumanMessage(render_claim(claim))],
            "steps": 0,
            "attempts": 0,
        }

    def screen_documents(state: ClaimState) -> dict[str, Any]:
        assert screen is not None
        screening = screen(state.get("claim") or {})
        if not screening.instructs_the_assessor:
            return {"screening": screening.model_dump()}
        return {"screening": screening.model_dump(), "proposal": referral_for(screening)}

    def after_screening(state: ClaimState) -> Literal["record", "investigate"]:
        return "record" if state.get("proposal") else "investigate"

    def investigate(state: ClaimState) -> dict[str, Any]:
        reply = investigator.invoke([SystemMessage(instructions), *state["messages"]])
        return {"messages": [reply], "steps": state.get("steps", 0) + 1}

    def after_investigation(state: ClaimState) -> Literal["tools", "decide"]:
        last = state["messages"][-1]
        wants_tools = isinstance(last, AIMessage) and bool(last.tool_calls)
        return "tools" if wants_tools and state.get("steps", 0) < max_steps else "decide"

    def decide(state: ClaimState) -> dict[str, Any]:
        conversation = [
            SystemMessage(instructions),
            *answered(state["messages"]),
            HumanMessage(prompts.DECIDE),
        ]
        proposal = decider.invoke(conversation)
        assert isinstance(proposal, ClaimDecision)
        return {"proposal": proposal.model_dump(mode="json")}

    def check(state: ClaimState) -> dict[str, Any]:
        proposal = state.get("proposal") or {}
        problems = problems_with(proposal, quotes_in(state["messages"]))
        if not problems:
            return {}
        return send_back(state, "That decision can't be recorded: " + " ".join(problems))

    def record(state: ClaimState, config: RunnableConfig) -> dict[str, Any]:
        proposal = state.get("proposal") or {}
        body = {
            key: proposal.get(key)
            for key in ("decision", "quote_id", "reason_code", "clause", "rationale")
        }
        body["thread_id"] = config.get("configurable", {}).get("thread_id")
        body["trace"] = trace_of(state["messages"])
        payout = quotes_in(state["messages"]).get(str(proposal.get("quote_id")))
        over_limit = False
        if proposal.get("decision") == Decision.APPROVE and payout is not None:
            body["payout_cents"] = round(float(payout) * 100)
            limit = (state.get("claim") or {}).get("facts", {}).get("approval_limit", "1000")
            over_limit = float(payout) > float(limit)
        try:
            operation = api.request_sign_off if over_limit else api.decide
            outcome = operation(state["claim_id"], body)
        except BackendRejected as rejected:
            return send_back(state, f"The claims system rejected that decision: {rejected}")
        if outcome.get("status") != "awaiting_sign_off":
            remember(state, outcome)
        return {"outcome": outcome}

    def remember(state: ClaimState, outcome: dict[str, Any]) -> None:
        """Keep a short note of the decided claim in the customer's memory, for their next claim."""
        claim = state.get("claim") or {}
        try:
            api.remember(
                claim["customer"]["id"],
                memory_of(claim, state.get("proposal") or {}, outcome),
                claim_id=state["claim_id"],
            )
        except Exception:  # memory is a convenience; failing to keep it must not fail the claim
            log.warning("Could not remember claim %s", state["claim_id"], exc_info=True)

    def await_sign_off(state: ClaimState) -> dict[str, Any]:
        outcome = state.get("outcome") or {}
        review = interrupt(
            {
                "claim_id": state["claim_id"],
                "payout": outcome.get("payout"),
                "proposal": state.get("proposal"),
            }
        )
        if review.get("action") == "sign_off":
            signed_off = {
                **outcome,
                "status": "approved",
                "payment_id": review.get("payment_id"),
                "signed_off_by": review.get("handler"),
            }
            remember(state, signed_off)
            return {"outcome": signed_off}
        return {
            "messages": [
                HumanMessage(prompts.sent_back(review.get("handler"), review.get("note")))
            ],
            "proposal": None,
            "outcome": None,
            "steps": 0,
            "attempts": 0,
        }

    def give_up(state: ClaimState) -> dict[str, Any]:
        return {
            "outcome": {
                "claim_id": state["claim_id"],
                "status": "left_for_handler",
                "error": f"No valid decision after {max_attempts} attempts.",
            }
        }

    def send_back(state: ClaimState, feedback: str) -> dict[str, Any]:
        return {
            "messages": [
                HumanMessage(f"{feedback}\nYour decision was: {json.dumps(state.get('proposal'))}")
            ],
            "attempts": state.get("attempts", 0) + 1,
            "proposal": None,
        }

    def retry(state: ClaimState) -> Literal["investigate", "give_up"]:
        return "investigate" if state.get("attempts", 0) < max_attempts else "give_up"

    def after_check(state: ClaimState) -> Literal["record", "investigate", "give_up"]:
        return "record" if state.get("proposal") is not None else retry(state)

    def after_record(state: ClaimState) -> str:
        outcome = state.get("outcome")
        if not outcome:
            return retry(state)
        return "await_sign_off" if outcome.get("status") == "awaiting_sign_off" else END

    def after_sign_off(state: ClaimState) -> str:
        return END if state.get("outcome") else "investigate"

    graph = StateGraph(ClaimState)
    graph.add_node("load", load)
    graph.add_node("investigate", investigate)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    graph.add_node("decide", decide)
    graph.add_node("check", check)
    graph.add_node("record", record)
    graph.add_node("await_sign_off", await_sign_off)
    graph.add_node("give_up", give_up)
    graph.add_edge(START, "load")
    if screen is None:
        graph.add_edge("load", "investigate")
    else:
        graph.add_node("screen", screen_documents)
        graph.add_edge("load", "screen")
        graph.add_conditional_edges("screen", after_screening, ["record", "investigate"])
    graph.add_conditional_edges("investigate", after_investigation, ["tools", "decide"])
    graph.add_edge("tools", "investigate")
    graph.add_edge("decide", "check")
    graph.add_conditional_edges("check", after_check, ["record", "investigate", "give_up"])
    graph.add_conditional_edges(
        "record", after_record, [END, "await_sign_off", "investigate", "give_up"]
    )
    graph.add_conditional_edges("await_sign_off", after_sign_off, [END, "investigate"])
    graph.add_edge("give_up", END)
    return graph.compile(checkpointer=checkpointer)


def render_claim(claim: dict[str, Any]) -> str:
    hidden = {"set_name", "status", "decision", "reviews", "agent_thread_id", "memories"}
    shown = {key: value for key, value in claim.items() if key not in hidden}
    return "Here is the claim to assess.\n\n" + json.dumps(shown, indent=1)


def answered(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Drop a trailing tool request nobody answered (when the step budget ran out mid-request)."""
    if messages and isinstance(messages[-1], AIMessage) and messages[-1].tool_calls:
        return messages[:-1]
    return messages


def quotes_in(messages: list[AnyMessage]) -> dict[str, str]:
    """Quote ids and payouts from this run's quote_payout results."""
    quotes: dict[str, str] = {}
    for message in messages:
        if (
            isinstance(message, ToolMessage)
            and message.name == "quote_payout"
            and message.status != "error"
        ):
            try:
                result = json.loads(str(message.content))
            except json.JSONDecodeError:
                continue
            quotes[result["quote_id"]] = result["payout"]
    return quotes


def problems_with(proposal: dict[str, Any], quotes: dict[str, str]) -> list[str]:
    try:
        decision = Decision(proposal.get("decision"))
    except ValueError:
        return [f"{proposal.get('decision')!r} is not approve, decline or refer."]
    problems = reason_problems(
        decision, str(proposal.get("reason_code")), str(proposal.get("clause"))
    )
    if decision == Decision.APPROVE:
        quote_id = proposal.get("quote_id")
        if quote_id not in quotes:
            problems.append(
                "An approval must cite the quote_id of a quote you got with quote_payout."
            )
        elif float(quotes[quote_id]) <= 0:
            problems.append("That quote pays nothing, so the claim is a decline: say why.")
    return problems


def trace_of(messages: list[AnyMessage], limit: int = 400) -> list[dict[str, Any]]:
    """Each tool call in the investigation, with its arguments and a summary of the answer."""
    results = {m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)}
    steps = []
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        for call in message.tool_calls:
            answer = results.get(call["id"] or "")
            text = str(answer.content) if answer is not None else "(no answer)"
            steps.append(
                {
                    "tool": call["name"],
                    "args": call["args"],
                    "result": text if len(text) <= limit else text[:limit] + "…",
                    "error": answer is not None and answer.status == "error",
                }
            )
    return steps


def memory_of(claim: dict[str, Any], proposal: dict[str, Any], outcome: dict[str, Any]) -> str:
    """A one-line note of how a claim was decided, for the customer's memory."""
    decided = {"approved": "approved", "declined": "declined", "referred": "referred to a handler"}
    status = decided.get(outcome.get("status", ""), outcome.get("status", "decided"))
    paid = (
        f" and ${float(outcome['payout']):,.2f} paid" if outcome.get("status") == "approved" else ""
    )
    reason = (proposal.get("rationale") or "").split(". ")[0].strip().rstrip(".")
    pet = claim.get("pet", {}).get("name", "the pet")
    note = (
        f"{claim.get('treatment_date')}: claim {claim.get('id')} for {pet} was {status}{paid} "
        f"({proposal.get('reason_code')}, clause {proposal.get('clause')}). {reason}."
    )
    return note[:600]


def claim_graph_for(
    settings: Settings,
    api: ClaimsAPI,
    checkpointer: Checkpointer,
    model: str | None = None,
    version: int | None = None,
) -> CompiledStateGraph:
    """The claim graph as it runs for real: a configuration version's instructions and model (the
    current version unless told otherwise), the injection screen and checkpoints."""
    config = api.config(version)
    return build_claim_graph(
        chat_model(settings, model or config["model"]),
        api,
        max_steps=settings.agent_max_steps,
        checkpointer=checkpointer,
        screen=make_screen(chat_model(settings, settings.screen_model, max_tokens=600)),
        instructions=config["instructions"],
    )
