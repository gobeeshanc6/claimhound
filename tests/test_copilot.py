from __future__ import annotations

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from claimhound.copilot.graph import SessionStore, build_copilot
from claimhound.copilot.handler_api import HandlerAPI
from tests.conftest import HANDLER, RecordingLink, signed_in
from tests.scripted import ScriptedModel, tool_call
from tests.test_sign_off import CLAIM_ID, pause

THREAD = "copilot-H-1-test"
CONFIG = RunnableConfig(configurable={"thread_id": THREAD})
PRIYA = {"name": "Priya Rahman", "role": "senior"}
BEN = {"name": "Ben Okafor", "role": "handler"}


def token(client: TestClient, email: str | None = None) -> str:
    headers = signed_in(client, email) if email else signed_in(client)
    return headers["Authorization"].split()[1]


def copilot(client: TestClient, replies: list, email: str | None = None):
    sessions = SessionStore(lambda t: HandlerAPI(client, t))
    sessions.open(THREAD, token(client, email))
    return build_copilot(
        ScriptedModel(replies=replies), sessions, checkpointer=InMemorySaver()
    ), sessions


def ask(graph, text: str, handler: dict = PRIYA):
    return graph.invoke({"messages": [HumanMessage(text)], "handler": handler}, CONFIG)


def tool_result(state: dict, name: str) -> ToolMessage:
    return next(m for m in state["messages"] if isinstance(m, ToolMessage) and m.name == name)


def test_it_looks_claims_up_through_the_handlers_session(client: TestClient):
    graph, _ = copilot(
        client,
        [tool_call("list_claims", "c1", status="received"), AIMessage("28 claims are waiting.")],
    )
    state = ask(graph, "What's waiting?")
    assert "CLM-2001" in str(tool_result(state, "list_claims").content)
    assert state["messages"][-1].content == "28 claims are waiting."


def test_signing_off_waits_for_the_handler_to_confirm(client: TestClient):
    pause(client, None)
    graph, _ = copilot(
        client,
        [tool_call("sign_off_payout", "c1", claim_id=CLAIM_ID), AIMessage("Signed off and paid.")],
    )
    paused = ask(graph, f"Sign off {CLAIM_ID}")
    question = paused["__interrupt__"][0].value
    assert question["action"] == "sign_off" and question["claim_id"] == CLAIM_ID
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["status"] == "awaiting_sign_off"

    state = graph.invoke(Command(resume={"confirmed": True}), CONFIG)
    assert "paid" in str(tool_result(state, "sign_off_payout").content)
    claim = client.get(f"/api/claims/{CLAIM_ID}").json()
    assert claim["status"] == "approved"
    assert claim["reviews"][0]["handler"] == "Priya Rahman"  # the handler, not the Copilot


def test_nothing_happens_without_confirmation(client: TestClient):
    pause(client, None)
    graph, _ = copilot(
        client, [tool_call("sign_off_payout", "c1", claim_id=CLAIM_ID), AIMessage("Left it.")]
    )
    ask(graph, f"Sign off {CLAIM_ID}")
    state = graph.invoke(Command(resume={"confirmed": False}), CONFIG)
    assert "was not signed off" in str(tool_result(state, "sign_off_payout").content)
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["status"] == "awaiting_sign_off"


def test_a_handlers_copilot_has_only_the_handlers_permissions(client: TestClient):
    pause(client, None)
    graph, _ = copilot(
        client,
        [
            tool_call("sign_off_payout", "c1", claim_id=CLAIM_ID),
            AIMessage("I can't do that for you."),
        ],
        email=HANDLER,
    )
    ask(graph, f"Sign off {CLAIM_ID}", BEN)
    state = graph.invoke(Command(resume={"confirmed": True}), CONFIG)
    refused = tool_result(state, "sign_off_payout")
    assert refused.status == "error" and "Only senior handlers" in str(refused.content)
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["status"] == "awaiting_sign_off"


def test_a_conversation_without_a_session_can_do_nothing(client: TestClient):
    graph, sessions = copilot(
        client, [tool_call("list_claims", "c1"), AIMessage("Please sign in.")]
    )
    sessions.close(THREAD)
    state = ask(graph, "What's waiting?")
    assert "no signed-in handler" in str(tool_result(state, "list_claims").content)


def test_it_remembers_how_each_handler_works(client: TestClient):
    seen = []

    def answer(messages):
        seen.append(str(messages[0].content))
        return AIMessage("Noted, I'll lead with payouts.")

    graph, _ = copilot(
        client, [tool_call("remember", "c1", note="Priya wants payouts first."), answer]
    )
    ask(graph, "Always tell me the payout first.")
    assert client.get("/api/me/notes").json() == [{"text": "Priya wants payouts first."}]
    assert "Priya wants payouts first." in seen[0]  # in its instructions from then on


def test_conversations_belong_to_their_handler(client: TestClient, agent_link: RecordingLink):
    thread = client.post("/api/copilot/threads").json()["thread_id"]
    assert thread.startswith("copilot-H-1-")
    sent = client.post(f"/api/copilot/threads/{thread}/messages", json={"text": "Hello"})
    assert sent.status_code == 200
    path, body = agent_link.copilot_calls[0]
    assert path == f"threads/{thread}/messages"
    assert body["handler"] == {"name": "Priya Rahman", "role": "senior"}
    assert body["token"] == client.headers["Authorization"].split()[1]  # the handler's own session

    bens = {**signed_in(client, HANDLER), "X-API-Key": ""}
    assert (
        client.post(
            f"/api/copilot/threads/{thread}/messages", json={"text": "Hi"}, headers=bens
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/copilot/threads", headers={"Authorization": "", "X-API-Key": ""}
        ).status_code
        == 401
    )


def test_the_agent_service_holds_conversations_and_confirmations(client: TestClient):
    from claimhound.agent.client import ClaimsAPI
    from claimhound.agent.graph import build_claim_graph
    from claimhound.agent.service import create_service

    pause(client, None)
    sessions = SessionStore(lambda t: HandlerAPI(client, t))
    model = ScriptedModel(
        replies=[tool_call("sign_off_payout", "c1", claim_id=CLAIM_ID), AIMessage("Paid it.")]
    )
    graph = build_copilot(model, sessions, checkpointer=InMemorySaver())
    api = ClaimsAPI(client)
    with TestClient(
        create_service(
            build_claim_graph(ScriptedModel(), api), api, copilot=graph, sessions=sessions
        )
    ) as service:
        priya = token(client)
        first = service.post(
            f"/copilot/threads/{THREAD}/messages",
            json={"text": f"Pay {CLAIM_ID}", "token": priya, "handler": PRIYA},
        ).json()
        assert first["pending"]["action"] == "sign_off" and first["tools"] == ["sign_off_payout"]
        history = service.get(f"/copilot/threads/{THREAD}").json()
        assert history["turns"][0] == {"role": "handler", "text": f"Pay {CLAIM_ID}"}
        assert history["pending"]["claim_id"] == CLAIM_ID

        done = service.post(
            f"/copilot/threads/{THREAD}/confirm", json={"confirmed": True, "token": priya}
        ).json()
        assert done["reply"] == "Paid it." and done["pending"] is None
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["status"] == "approved"


def test_an_empty_list_says_so(client: TestClient):
    graph, _ = copilot(
        client,
        [
            tool_call("list_claims", "c1", status="awaiting_sign_off"),
            AIMessage("Nothing is waiting for you."),
        ],
    )
    result = str(tool_result(ask(graph, "Anything for me?"), "list_claims").content)
    assert '"count": 0' in result and "No claims have that status." in result
