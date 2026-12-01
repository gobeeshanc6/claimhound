"""Run the claim agent from the command line.

uv run -m claimhound.agent CLM-2001 CLM-2002   # specific claims
uv run -m claimhound.agent --all               # every claim waiting in the queue
uv run -m claimhound.agent --all --local       # without starting the API server
"""

from __future__ import annotations

import argparse
import time

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.graph import build_claim_graph
from claimhound.agent.llm import chat_model
from claimhound.config import settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Assess claims with the ClaimHound agent.")
    parser.add_argument("claims", nargs="*", help="claim ids, e.g. CLM-2001")
    parser.add_argument(
        "--all", action="store_true", help="assess every claim waiting in the queue"
    )
    parser.add_argument("--local", action="store_true", help="run the backend in this process")
    parser.add_argument("--model", help="OpenRouter model id (default: CLAIMHOUND_AGENT_MODEL)")
    args = parser.parse_args()

    config = settings()
    api = local_api() if args.local else ClaimsAPI.from_settings(config)
    claim_ids = args.claims or ([claim["id"] for claim in api.queue()] if args.all else [])
    if not claim_ids:
        parser.error("name some claims or pass --all")

    graph = build_claim_graph(chat_model(config, args.model), api, max_steps=config.agent_max_steps)
    for claim_id in claim_ids:
        started = time.perf_counter()
        state = graph.invoke(
            {"claim_id": claim_id}, {"recursion_limit": 4 * config.agent_max_steps}
        )
        outcome, proposal = state.get("outcome") or {}, state.get("proposal") or {}
        print(
            f"{claim_id}  {outcome.get('status', '?'):<18} {proposal.get('decision', '-'):<8} "
            f"{proposal.get('reason_code', '-'):<26} clause {proposal.get('clause', '-'):<4} "
            f"${outcome.get('payout', '0')!s:>9}  {state.get('steps', 0):>2} steps  "
            f"{time.perf_counter() - started:5.1f}s"
        )
        print(f"    {proposal.get('rationale', outcome.get('error', ''))}")


def local_api() -> ClaimsAPI:
    from fastapi.testclient import TestClient

    from claimhound.backend.app import create_app

    key = settings().api_key or "local"
    return ClaimsAPI(TestClient(create_app(agent_api_key=key), headers={"X-API-Key": key}))


if __name__ == "__main__":
    main()
