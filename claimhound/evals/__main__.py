"""Evaluate the claim agent on a labelled set.

    uv run -m claimhound.evals --set eval --local            # all 38 claims, backend in-process
    uv run -m claimhound.evals --set held_out --workers 10   # against the running API
    uv run -m claimhound.evals --set eval --limit 5 --local  # a quick check on five claims
    uv run -m claimhound.evals --regrade EV1A2B3C --local    # judge a finished run again

Each run works on fresh copies of the set. The backend scores the decisions against the labels and
has an LLM judge grade each explanation; this prints the measures and the misses.
"""

from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph

from claimhound.agent.__main__ import local_api
from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import build_claim_graph
from claimhound.config import settings
from claimhound.evals.pricing import cost
from claimhound.llm import chat_model


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the ClaimHound agent.")
    parser.add_argument("--set", default="eval", choices=["eval", "held_out"])
    parser.add_argument("--model", help="OpenRouter model id (default: CLAIMHOUND_AGENT_MODEL)")
    parser.add_argument("--workers", type=int, default=8, help="claims assessed at once")
    parser.add_argument("--limit", type=int, help="only the first N claims of the set")
    parser.add_argument("--local", action="store_true", help="run the backend in this process")
    parser.add_argument("--regrade", metavar="RUN", help="score and judge a finished run again")
    args = parser.parse_args()

    config = settings()
    model = args.model or config.agent_model
    api = local_api() if args.local else ClaimsAPI.from_settings(config)
    if args.regrade:
        report(api.regrade_eval(args.regrade))
        return
    started = api.start_eval(args.set, model, args.limit)
    claim_ids: list[str] = started["claim_ids"]
    print(f"{started['run_id']}: {len(claim_ids)} claims from the {args.set} set on {model}")

    graph = build_claim_graph(
        chat_model(config, model),
        api,
        max_steps=config.agent_max_steps,
        checkpointer=InMemorySaver(),
    )
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        telemetry = list(pool.map(lambda claim_id: assess(graph, claim_id, model), claim_ids))

    run = api.finish_eval(started["run_id"], telemetry)
    report(run)


def assess(graph: CompiledStateGraph, claim_id: str, model: str) -> dict[str, Any]:
    usage = UsageMetadataCallbackHandler()
    config = RunnableConfig(
        configurable={"thread_id": claim_id},
        callbacks=[usage],
        recursion_limit=4 * settings().agent_max_steps,
    )
    started = time.perf_counter()
    error, steps = None, 0
    try:
        state = graph.invoke({"claim_id": claim_id}, config)
        steps = state.get("steps", 0)
    except Exception as failure:  # one claim failing is a result to report, not a reason to stop
        error = f"{type(failure).__name__}: {failure}"
    tokens_in = sum(u.get("input_tokens", 0) for u in usage.usage_metadata.values())
    tokens_out = sum(u.get("output_tokens", 0) for u in usage.usage_metadata.values())
    seconds = round(time.perf_counter() - started, 1)
    print(
        f"  {claim_id}  {seconds:5.1f}s  {steps:>2} steps{'  ' + error if error else ''}",
        flush=True,
    )
    return {
        "claim_id": claim_id,
        "seconds": seconds,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "cost_usd": str(cost(model, tokens_in, tokens_out)),
        "steps": steps,
        "error": error,
    }


def report(run: dict[str, Any]) -> None:
    m = run["metrics"]
    print(f"\n{run['id']} on the {run['set_name']} set, {run['model']}")
    rows = [
        ("Accuracy (decision and payout)", f"{m['accuracy']:.1%}"),
        ("Decision accuracy", f"{m['decision_accuracy']:.1%}"),
        ("Reason code accuracy", f"{m['reason_accuracy']:.1%}"),
        ("Clause accuracy", f"{m['clause_accuracy']:.1%}"),
        ("Straight-through rate", f"{m['straight_through_rate']:.1%}"),
        (
            "Cost of mistakes",
            f"${m['cost_of_mistakes']} (${m['cost_of_mistakes_per_claim']} a claim)",
        ),
        ("Judge's grade (0-3)", f"{m['judge_grade']}" if m["judge_grade"] is not None else "-"),
        ("Model cost", f"${m['model_cost_usd']} (${m['model_cost_per_claim_usd']} a claim)"),
        ("Time per claim", f"{m['seconds_per_claim']}s"),
    ]
    for label, value in rows:
        print(f"  {label:<32} {value}")
    misses = [item for item in run["items"] if not item["correct"] or not item["reason_correct"]]
    if misses:
        print("\nMisses:")
    for item in misses:
        expected, actual = item["expected"], item["actual"]
        print(
            f"  {item['source_id']}  expected {expected['decision']} {expected['reason_code']} "
            f"{expected['payout']}, got {actual['decision']} {actual['reason_code']} {actual['payout']}"
            f"  [{item['mistake'] or 'reason code'}]"
        )


if __name__ == "__main__":
    main()
