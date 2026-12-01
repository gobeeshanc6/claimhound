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
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from claimhound.agent.__main__ import local_api
from claimhound.agent.client import ClaimsAPI
from claimhound.agent.dispatcher import build_dispatcher, dispatch_config
from claimhound.agent.graph import claim_graph_for
from claimhound.config import Settings, settings
from claimhound.evals.pricing import cost


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the ClaimHound agent.")
    parser.add_argument("--set", default="eval", choices=["eval", "held_out"])
    parser.add_argument("--model", help="OpenRouter model id (default: the version's model)")
    parser.add_argument("--version", type=int, help="the configuration version (default: current)")
    parser.add_argument(
        "--workers", type=int, default=10, help="claim agents working at once (max 25)"
    )
    parser.add_argument("--limit", type=int, help="only the first N claims of the set")
    parser.add_argument("--local", action="store_true", help="run the backend in this process")
    parser.add_argument("--regrade", metavar="RUN", help="score and judge a finished run again")
    args = parser.parse_args()

    config = settings()
    api = local_api() if args.local else ClaimsAPI.from_settings(config)
    if args.regrade:
        report(api.regrade_eval(args.regrade))
        return
    report(
        run_evaluation(api, config, args.set, args.workers, args.limit, args.model, args.version)
    )


def run_evaluation(
    api: ClaimsAPI,
    config: Settings,
    set_name: str,
    workers: int = 10,
    limit: int | None = None,
    model: str | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    """Evaluate a configuration version (the current one by default) on a labelled set."""
    agent = api.config(version)
    chosen: str = model or agent["model"]
    started = api.start_eval(set_name, chosen, limit, agent["version"])
    claim_ids: list[str] = started["claim_ids"]
    print(
        f"{started['run_id']}: {len(claim_ids)} claims from the {set_name} set, "
        f"version {agent['version']} on {chosen}",
        flush=True,
    )
    graph = claim_graph_for(config, api, InMemorySaver(), chosen, agent["version"])
    dispatcher = build_dispatcher(graph, api, config.agent_max_steps)
    state = dispatcher.invoke({"claim_ids": claim_ids}, dispatch_config(workers))
    return api.finish_eval(started["run_id"], [telemetry(result) for result in state["results"]])


def telemetry(result: dict[str, Any]) -> dict[str, Any]:
    """What the backend records about one claim's run: time, tokens and what they cost."""
    tokens_in = sum(t["input"] for t in result["tokens"].values())
    tokens_out = sum(t["output"] for t in result["tokens"].values())
    spent = sum(cost(model, t["input"], t["output"]) for model, t in result["tokens"].items())
    print(
        f"  {result['claim_id']}  {result['seconds']:5.1f}s  {result['steps']:>2} steps  "
        f"{result['status']}{'  ' + result['error'] if result['error'] else ''}"
    )
    return {
        "claim_id": result["claim_id"],
        "seconds": result["seconds"],
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "cost_usd": str(spent),
        "steps": result["steps"],
        "error": result["error"],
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
