"""Run the claim agent from the command line.

uv run -m claimhound.agent CLM-2001 CLM-2002   # assess specific claims
uv run -m claimhound.agent --all               # every claim waiting in the queue
uv run -m claimhound.agent --all --local       # with the backend in this process

# Review a claim paused for sign-off. Its graph resumes from the checkpoint, in a new process.
uv run -m claimhound.agent --local --sign-off CLM-2006 --handler "Priya Rahman"
uv run -m claimhound.agent --local --send-back CLM-2006 --handler "Priya Rahman" --note "..."
"""

from __future__ import annotations

import argparse
import threading
import time
import uuid
from typing import Any

from langgraph.types import Command

from claimhound.agent.checkpoints import open_checkpointer
from claimhound.agent.client import ClaimsAPI
from claimhound.agent.dispatcher import build_dispatcher, dispatch_config
from claimhound.agent.graph import build_claim_graph
from claimhound.agent.service import run_config
from claimhound.config import settings
from claimhound.llm import chat_model


def main() -> None:
    parser = argparse.ArgumentParser(description="Assess claims with the ClaimHound agent.")
    parser.add_argument("claims", nargs="*", help="claim ids, e.g. CLM-2001")
    parser.add_argument("--all", action="store_true", help="assess every claim in the queue")
    parser.add_argument("--local", action="store_true", help="run the backend in this process")
    parser.add_argument(
        "--agents", type=int, default=1, help="claim agents working at once (max 25)"
    )
    parser.add_argument("--model", help="OpenRouter model id (default: CLAIMHOUND_AGENT_MODEL)")
    review = parser.add_mutually_exclusive_group()
    review.add_argument("--sign-off", metavar="CLAIM", help="sign off a paused claim's payout")
    review.add_argument("--send-back", metavar="CLAIM", help="send a paused claim back with a note")
    parser.add_argument("--handler", default="Claims handler", help="who is reviewing")
    parser.add_argument("--note", default="", help="the handler's note (needed to send back)")
    args = parser.parse_args()

    config = settings()
    api = local_api() if args.local else ClaimsAPI.from_settings(config)
    with open_checkpointer(config) as saver:
        graph = build_claim_graph(
            chat_model(config, args.model),
            api,
            max_steps=config.agent_max_steps,
            checkpointer=saver,
        )
        if args.sign_off or args.send_back:
            claim_id = args.sign_off or args.send_back
            action = "sign-off" if args.sign_off else "send-back"
            body = {"handler": args.handler, "note": args.note}
            outcome = api.http.request("POST", f"/api/claims/{claim_id}/{action}", json=body)
            outcome.raise_for_status()
            reviewed = outcome.json()
            resume = {**body, "action": reviewed["action"], "payment_id": reviewed["payment_id"]}
            report(
                claim_id, graph.invoke(Command(resume=resume), run_config(reviewed["thread_id"]))
            )
            return

        claim_ids = args.claims or ([c["id"] for c in api.queue()] if args.all else [])
        if not claim_ids:
            parser.error("name some claims, pass --all, or review one with --sign-off/--send-back")
        if args.agents > 1:
            dispatcher = build_dispatcher(graph, api, config.agent_max_steps)
            state = dispatcher.invoke({"claim_ids": claim_ids}, dispatch_config(args.agents))
            for result in sorted(state.get("results", []), key=lambda r: r["claim_id"]):
                print(
                    f"{result['claim_id']}  {result['status']:<20} {result['seconds']:5.1f}s"
                    f"{'  ' + result['error'] if result['error'] else ''}"
                )
            print(state["summary"])
            return
        for claim_id in claim_ids:
            started = time.perf_counter()
            thread_id = f"{claim_id}-{uuid.uuid4().hex[:8]}"
            state = graph.invoke({"claim_id": claim_id}, run_config(thread_id))
            report(claim_id, state, time.perf_counter() - started)


def report(claim_id: str, state: dict[str, Any], seconds: float | None = None) -> None:
    outcome, proposal = state.get("outcome") or {}, state.get("proposal") or {}
    status = outcome.get("status", "?")
    if "__interrupt__" in state:
        status = "paused for sign-off"
    timing = f"  {state.get('steps', 0):>2} steps  {seconds:5.1f}s" if seconds is not None else ""
    print(
        f"{claim_id}  {status:<20} {proposal.get('decision', '-'):<8} "
        f"{proposal.get('reason_code', '-'):<26} clause {proposal.get('clause', '-'):<4} "
        f"${outcome.get('payout', '0')!s:>9}{timing}"
    )
    print(f"    {proposal.get('rationale', outcome.get('error', ''))}")


def local_api() -> ClaimsAPI:
    from fastapi.testclient import TestClient

    from claimhound.backend.app import create_app

    key = settings().api_key or "local"
    app = create_app(agent_api_key=key, link_agent=False)  # this process resumes the graph itself
    return ClaimsAPI(TestClient(app, headers={"X-API-Key": key}), lock=threading.Lock())


if __name__ == "__main__":
    main()
