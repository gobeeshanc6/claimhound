from __future__ import annotations

from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from claimhound.agent.client import ClaimsAPI
from claimhound.agent.prompts import ASSESSOR
from claimhound.improver.graph import Proposal, build_improver, evidence_from
from tests.conftest import HANDLER, RecordingLink, signed_in
from tests.scripted import ScriptedModel

THREAD = RunnableConfig(configurable={"thread_id": "round-1"})
ALLOWED = ["anthropic/claude-haiku-5.5", "deepseek/deepseek-v4.1-flash"]
GOOD = {
    "accuracy": 1.0,
    "cost_of_mistakes_per_claim": "0.00",
    "straight_through_rate": 0.895,
    "judge_grade": 2.9,
    "model_cost_per_claim_usd": "0.0067",
    "seconds_per_claim": 24.0,
    "model_cost_usd": "0.25",
}


class FakeEvaluations:
    """Stands in for real evaluation runs: each version gets the measures the test gives it."""

    def __init__(self, by_version: dict[int, dict]) -> None:
        self.by_version = by_version
        self.runs: list[tuple[str, int]] = []

    def __call__(self, set_name: str, version: int) -> dict:
        self.runs.append((set_name, version))
        return {"metrics": self.by_version[version], "items": []}


def proposal(
    model: str = "deepseek/deepseek-v4.1-flash",
    reason: str = "Every claim was right, so "
    "a cheaper model should keep accuracy and halve the cost.",
) -> Proposal:
    return Proposal(
        reason=reason, instructions=ASSESSOR + "\nPrefer one targeted search per rule.", model=model
    )


def improver(
    client: TestClient, proposals: list[Proposal], evaluations: FakeEvaluations, budget: float = 5.0
):
    return build_improver(
        ScriptedModel(decisions=list(proposals)),
        ClaimsAPI(client),
        evaluations,
        allowed_models=ALLOWED,
        budget_usd=budget,
        checkpointer=InMemorySaver(),
    )


def start_round(client: TestClient) -> str:
    response = client.post("/api/improvement/rounds")
    assert response.status_code == 202
    return response.json()["id"]


def test_the_first_version_is_the_hand_written_one(client: TestClient):
    config = client.get("/api/config").json()
    assert config["version"] == 1 and config["instructions"] == ASSESSOR


def test_an_approved_cheaper_version_that_keeps_accuracy_is_kept(
    client: TestClient, agent_link: RecordingLink
):
    round_id = start_round(client)
    assert agent_link.improving == round_id
    evaluations = FakeEvaluations({1: GOOD, 2: {**GOOD, "model_cost_per_claim_usd": "0.0029"}})
    graph = improver(client, [proposal()], evaluations)

    paused = graph.invoke({"round_id": round_id}, THREAD)
    assert paused["__interrupt__"][0].value["version"] == 2
    waiting = client.get("/api/improvement/rounds").json()[0]
    assert waiting["status"] == "awaiting_approval"
    assert "+Prefer one targeted search per rule." in waiting["proposal"]["diff"]

    client.post(f"/api/improvement/rounds/{round_id}/review", json={"approve": True})
    state = graph.invoke(Command(resume={"approve": True}), THREAD)

    assert state["verdict"]["keep"] is True
    assert evaluations.runs == [
        ("eval", 1),
        ("held_out", 1),
        ("held_out", 1),
        ("held_out", 2),
        ("held_out", 2),
    ]
    current = client.get("/api/config").json()
    assert (current["version"], current["model"]) == (2, "deepseek/deepseek-v4.1-flash")
    assert current["approved_by"] == "Priya Rahman"
    finished = client.get("/api/improvement/rounds").json()[0]
    assert (finished["status"], finished["outcome"]) == ("finished", "kept")


def test_a_rejected_proposal_is_retried_with_the_note_and_a_worse_one_rolled_back(
    client: TestClient,
):
    round_id = start_round(client)
    evaluations = FakeEvaluations({1: GOOD, 3: {**GOOD, "accuracy": 0.974}})
    graph = improver(
        client,
        [
            proposal(),
            proposal(
                model="anthropic/claude-haiku-5.5",
                reason="Tighter wording on referrals should help.",
            ),
        ],
        evaluations,
    )
    graph.invoke({"round_id": round_id}, THREAD)

    note = "Don't switch models this round: keep Haiku and work on the instructions."
    client.post(f"/api/improvement/rounds/{round_id}/review", json={"approve": False, "note": note})
    again = graph.invoke(Command(resume={"approve": False, "note": note}), THREAD)
    assert again["__interrupt__"][0].value["version"] == 3
    assert client.get("/api/config/versions/2").json()["status"] == "rejected"

    client.post(f"/api/improvement/rounds/{round_id}/review", json={"approve": True})
    state = graph.invoke(Command(resume={"approve": True}), THREAD)
    assert state["verdict"]["keep"] is False
    assert "accuracy got worse" in state["verdict"]["reasons"][0]
    assert client.get("/api/config").json()["version"] == 1
    assert client.get("/api/config/versions/3").json()["status"] == "rolled_back"


def test_a_round_ends_when_every_proposal_is_rejected(client: TestClient):
    round_id = start_round(client)
    graph = improver(client, [proposal(), proposal()], FakeEvaluations({1: GOOD}))
    state = graph.invoke({"round_id": round_id}, THREAD)
    for _ in range(2):
        client.post(
            f"/api/improvement/rounds/{round_id}/review",
            json={"approve": False, "note": "Not this."},
        )
        state = graph.invoke(Command(resume={"approve": False, "note": "Not this."}), THREAD)
    assert state["verdict"]["reasons"] == ["The handler rejected every proposal in this round."]
    assert client.get("/api/improvement/rounds").json()[0]["outcome"] == "rejected"


def test_the_spending_limit_stops_a_round_before_it_overspends(client: TestClient):
    round_id = start_round(client)
    evaluations = FakeEvaluations({1: GOOD, 2: GOOD})
    graph = improver(client, [proposal()], evaluations, budget=0.4)
    graph.invoke({"round_id": round_id}, THREAD)
    client.post(f"/api/improvement/rounds/{round_id}/review", json={"approve": True})
    state = graph.invoke(Command(resume={"approve": True}), THREAD)
    assert "spending limit" in state["verdict"]["reasons"][0]
    assert evaluations.runs == [("eval", 1)]  # no held-out run was started
    assert client.get("/api/config").json()["version"] == 1


def test_only_senior_handlers_run_and_review_rounds(client: TestClient):
    handler = {**signed_in(client, HANDLER), "X-API-Key": ""}
    assert client.post("/api/improvement/rounds", headers=handler).status_code == 403
    round_id = start_round(client)
    assert client.post("/api/improvement/rounds").status_code == 422  # one round at a time
    review = client.post(
        f"/api/improvement/rounds/{round_id}/review", json={"approve": True}, headers=handler
    )
    assert review.status_code == 403


def test_evidence_shows_misses_without_the_labels_of_other_sets():
    evaluation = {
        "metrics": {"accuracy": 0.97},
        "items": [
            {
                "correct": False,
                "reason_correct": False,
                "mistake": "wrongful decline",
                "expected": {
                    "decision": "approve",
                    "reason_code": "covered",
                    "clause": "3.2",
                    "reason": "An unrelated history.",
                },
                "actual": {
                    "decision": "decline",
                    "reason_code": "pre_existing",
                    "clause": "6.1",
                    "rationale": "Earlier eye problem.",
                },
            },
            {
                "correct": True,
                "reason_correct": True,
                "judge": {"grade": 2, "reasoning": "Blurred the excess."},
            },
        ],
    }
    text = evidence_from(evaluation)
    assert "Wrong (wrongful decline)" in text and "Blurred the excess." in text
