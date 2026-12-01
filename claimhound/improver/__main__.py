"""Run an improvement round from the command line, approving or rejecting the proposal here.

    uv run -m claimhound.improver --local

It evaluates the current version, has the improver propose a new one, shows you its reason and the diff,
and asks whether to approve it. An approved version is evaluated on the held-out set and kept or rolled
back by the rule in `rules.py`. A round spends up to CLAIMHOUND_IMPROVER_BUDGET (default $2).
"""

from __future__ import annotations

import argparse
import uuid

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from claimhound.agent.__main__ import local_api
from claimhound.agent.client import ClaimsAPI
from claimhound.config import settings
from claimhound.improver.graph import improver_for


def main() -> None:
    parser = argparse.ArgumentParser(description="Run an improvement round.")
    parser.add_argument("--local", action="store_true", help="run the backend in this process")
    parser.add_argument(
        "--handler",
        default="priya.rahman@kibblemutual.example",
        help="the senior handler reviewing the proposal",
    )
    args = parser.parse_args()

    config = settings()
    api = local_api() if args.local else ClaimsAPI.from_settings(config)
    token = api.sign_in(args.handler, config.handler_password)["token"]
    headers = {"Authorization": f"Bearer {token}"}
    round_ = api.http.request("POST", "/api/improvement/rounds", headers=headers).json()
    if "id" not in round_:
        raise SystemExit(round_.get("detail", round_))
    thread = RunnableConfig(configurable={"thread_id": f"{round_['id']}-{uuid.uuid4().hex[:8]}"})
    improver = improver_for(config, api, InMemorySaver())

    state = improver.invoke({"round_id": round_["id"]}, thread)
    while "__interrupt__" in state:
        version = state["__interrupt__"][0].value["version"]
        proposal = api.config(version)
        print(f"\nThe improver proposes version {version} on {proposal['model']}.")
        print(f"Reason: {proposal['reason']}\n")
        print(proposal["diff"] or "(the instructions are unchanged)")
        approve = (
            input("Approve and evaluate it on the held-out set? [y/N] ").strip().lower() == "y"
        )
        note = "" if approve else input("Why not? (the improver reads this) ")
        api.http.request(
            "POST",
            f"/api/improvement/rounds/{round_['id']}/review",
            json={"approve": approve, "note": note},
            headers=headers,
        )
        state = improver.invoke(Command(resume={"approve": approve, "note": note}), thread)

    verdict = state.get("verdict", {})
    print(
        f"\n{'Kept' if verdict.get('keep') else 'Not kept'}: "
        + "; ".join(verdict.get("reasons", []))
    )


if __name__ == "__main__":
    main()
