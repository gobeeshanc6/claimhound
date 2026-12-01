"""The improver: an agent that proposes better versions of the claim agent's configuration.

    gather → propose → await_review (interrupt) → evaluate → verdict
                ↑______________| rejected, with the handler's note

It reads an evaluation of the current version, proposes a new version (instructions and model) with its
reason, and waits for a senior handler to approve or reject it. An approved version is evaluated on the
held-out set, which the improver never sees, and the keep-or-roll-back rule in `rules.py` decides. The
improver cannot change the rule, the labels, the evaluation sets or its own spending limit.
"""

from __future__ import annotations

import contextvars
import json
import operator
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer, interrupt
from pydantic import BaseModel, Field

from claimhound.agent.client import ClaimsAPI
from claimhound.config import Settings
from claimhound.improver.rules import judge_change
from claimhound.llm import chat_model

# set_name, configuration version -> the finished evaluation run, with its metrics and items
Evaluate = Callable[[str, int], dict[str, Any]]

IMPROVER = """\
You improve Kibble Mutual's claims agent: the instructions and model that decide vet-fee claims. You
are shown the current instructions, the model they run on, and an evaluation of them on labelled claims:
the measures, every claim decided wrongly or for the wrong reason, and explanations a judge marked down.

Propose one focused change that should make the agent better on claims it has not seen:
- If it makes mistakes, find the misunderstanding behind them and fix it with a general rule. Never
  mention a particular claim, pet or customer: the change will be tested on a held-out set.
- If it decides every claim correctly, make it cheaper or faster without losing accuracy: a cheaper
  model from the allowed list, or instructions that lead to fewer, better-aimed lookups.
- Keep what works. Rewrite only what the evidence says needs changing.

Give the complete new instructions, the model, and the reason: what the evidence shows and why your
change should help. A handler reads your reason before approving the change."""


class Proposal(BaseModel):
    reason: str = Field(description="What the evidence shows and why this change should help.")
    instructions: str = Field(description="The complete new instructions for the claims agent.")
    model: str = Field(description="The model to run them on, from the allowed list.")


class ImproverState(TypedDict):
    round_id: str
    current: NotRequired[dict[str, Any]]
    evidence: NotRequired[str]
    version: NotRequired[int | None]
    proposal: NotRequired[dict[str, Any] | None]
    notes: NotRequired[Annotated[list[str], operator.add]]
    rejections: NotRequired[int]
    spent: NotRequired[Annotated[float, operator.add]]
    verdict: NotRequired[dict[str, Any]]


def build_improver(
    model: BaseChatModel,
    api: ClaimsAPI,
    evaluate: Evaluate,
    *,
    allowed_models: list[str],
    budget_usd: float,
    held_out_runs: int = 2,
    max_rejections: int = 2,
    checkpointer: Checkpointer = None,
) -> CompiledStateGraph:
    proposer = model.with_structured_output(Proposal)

    def run(set_name: str, version: int) -> dict[str, Any]:
        """An evaluation, in a fresh context: it is not part of the improver's own thread."""
        return contextvars.Context().run(evaluate, set_name, version)

    def gather(state: ImproverState) -> dict[str, Any]:
        current = api.config()
        evaluation = run("eval", current["version"])
        return {
            "current": current,
            "evidence": evidence_from(evaluation),
            "spent": cost_of(evaluation),
            "rejections": 0,
        }

    def propose(state: ImproverState) -> dict[str, Any]:
        current = state.get("current") or {}
        notes = state.get("notes", [])
        prompt = (
            f"Current model: {current.get('model')}\n"
            f"Allowed models: {', '.join(allowed_models)}\n\n"
            f"Current instructions:\n<<<\n{current.get('instructions')}\n>>>\n\n"
            f"Evaluation of the current version on the eval set:\n{state.get('evidence')}\n"
            + (
                "\nA handler rejected earlier proposals in this round, saying:\n"
                + "\n".join(f"- {note}" for note in notes)
                if notes
                else ""
            )
        )
        proposal = proposer.invoke([SystemMessage(IMPROVER), HumanMessage(prompt)])
        assert isinstance(proposal, Proposal)
        if proposal.model not in allowed_models:
            proposal.model = str(current.get("model"))
        version = api.propose(state["round_id"], proposal.model_dump())
        return {"proposal": proposal.model_dump(), "version": version["version"]}

    def await_review(state: ImproverState) -> dict[str, Any]:
        review = interrupt({"round_id": state["round_id"], "version": state.get("version")})
        if review.get("approve"):
            return {}
        return {
            "notes": [str(review.get("note", ""))],
            "rejections": state.get("rejections", 0) + 1,
            "proposal": None,
        }

    def after_review(state: ImproverState) -> Literal["evaluate", "propose", "give_up"]:
        if state.get("proposal") is not None:
            return "evaluate"
        return "propose" if state.get("rejections", 0) < max_rejections else "give_up"

    def evaluate_change(state: ImproverState) -> dict[str, Any]:
        current = state.get("current") or {}
        candidate = state.get("version")
        assert candidate is not None
        spent = state.get("spent", 0.0)
        baseline = list(api.config(current["version"]).get("held_out", []))
        tried: list[dict[str, Any]] = []
        jobs = [current["version"]] * max(0, held_out_runs - len(baseline)) + [
            candidate
        ] * held_out_runs
        estimate = spent or 0.5  # the sets are the same size: a run costs about what the last did
        for version in jobs:
            if spent + estimate > budget_usd:
                verdict = {
                    "keep": False,
                    "reasons": [f"The round's ${budget_usd:.2f} spending limit would be exceeded."],
                }
                api.settle_round(state["round_id"], False, verdict, f"{spent:.4f}")
                return {"verdict": verdict, "spent": spent - state.get("spent", 0.0)}
            evaluation = run("held_out", version)
            estimate = cost_of(evaluation) or estimate
            spent += cost_of(evaluation)
            (baseline if version == current["version"] else tried).append(evaluation["metrics"])
        decision = judge_change(baseline, tried)
        verdict = decision.model_dump()
        api.settle_round(state["round_id"], decision.keep, verdict, f"{spent:.4f}")
        return {"verdict": verdict, "spent": spent - state.get("spent", 0.0)}

    def give_up(state: ImproverState) -> dict[str, Any]:
        verdict = {"keep": False, "reasons": ["The handler rejected every proposal in this round."]}
        api.finish_round(state["round_id"], "rejected", verdict)
        return {"verdict": verdict}

    graph = StateGraph(ImproverState)
    graph.add_node("gather", gather)
    graph.add_node("propose", propose)
    graph.add_node("await_review", await_review)
    graph.add_node("evaluate", evaluate_change)
    graph.add_node("give_up", give_up)
    graph.add_edge(START, "gather")
    graph.add_edge("gather", "propose")
    graph.add_edge("propose", "await_review")
    graph.add_conditional_edges("await_review", after_review, ["evaluate", "propose", "give_up"])
    graph.add_edge("evaluate", END)
    graph.add_edge("give_up", END)
    return graph.compile(checkpointer=checkpointer)


def cost_of(evaluation: dict[str, Any]) -> float:
    return float(Decimal(str((evaluation.get("metrics") or {}).get("model_cost_usd", "0"))))


def evidence_from(evaluation: dict[str, Any], limit: int = 12) -> str:
    """What the improver sees of an evaluation: the measures and the claims it got wrong."""
    metrics = evaluation.get("metrics") or {}
    items = evaluation.get("items", [])
    misses = [i for i in items if not i.get("correct") or not i.get("reason_correct")]
    weak = [
        i for i in items if i.get("judge") and i["judge"].get("grade", 3) < 3 and i not in misses
    ]
    lines = [f"Measures: {json.dumps(metrics)}"]
    if not misses:
        lines.append("Every claim was decided correctly, for the right reason, to the cent.")
    for item in misses[:limit]:
        expected, actual = item.get("expected", {}), item.get("actual", {})
        lines.append(
            f"- Wrong ({item.get('mistake') or 'reason code'}): the handler decided "
            f"{expected.get('decision')} ({expected.get('reason_code')}, {expected.get('clause')}) "
            f"because {expected.get('reason')}; the agent decided {actual.get('decision')} "
            f"({actual.get('reason_code')}, {actual.get('clause')}): {actual.get('rationale')}"
        )
    for item in weak[: max(0, limit - len(misses))]:
        lines.append(
            f"- Right, but the judge marked the explanation down: {item['judge']['reasoning']}"
        )
    return "\n".join(lines)


def improver_for(
    settings: Settings, api: ClaimsAPI, checkpointer: Checkpointer
) -> CompiledStateGraph:
    """The improver as it runs for real: real evaluations, the configured model, budget and limits."""
    from claimhound.evals.__main__ import run_evaluation

    def evaluate(set_name: str, version: int) -> dict[str, Any]:
        return run_evaluation(api, settings, set_name, version=version)

    return build_improver(
        chat_model(settings, settings.improver_model, max_tokens=8000),
        api,
        evaluate,
        allowed_models=settings.improver_models,
        budget_usd=settings.improver_budget_usd,
        checkpointer=checkpointer,
    )
