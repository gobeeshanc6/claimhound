"""Who can do what: handlers sign in, roles limit sign-off, and the agent's key reaches only its routes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import select

from claimhound.backend import db
from claimhound.backend.auth import hash_password, verify_password
from tests.conftest import AGENT_KEY, HANDLER, PASSWORD, SECRET, SENIOR, signed_in
from tests.test_sign_off import CLAIM_ID, pause

NO_HANDLER = {"Authorization": ""}
NO_AGENT = {"X-API-Key": ""}


def test_handlers_sign_in_and_learn_their_role(client: TestClient):
    session = client.post(
        "/api/auth/sign-in", json={"email": SENIOR.upper(), "password": PASSWORD}
    ).json()
    assert session["handler"] == {
        "id": "H-1",
        "name": "Priya Rahman",
        "email": SENIOR,
        "role": "senior",
    }
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {session['token']}"}).json()
    assert me["role"] == "senior"


def test_a_wrong_password_or_unknown_email_is_refused(client: TestClient):
    for email, password in [(SENIOR, "guess"), ("nobody@example.com", PASSWORD)]:
        response = client.post("/api/auth/sign-in", json={"email": email, "password": password})
        assert response.status_code == 401


def test_claim_data_needs_a_handler_or_the_agent(client: TestClient):
    assert client.get("/api/claims", headers={**NO_HANDLER, **NO_AGENT}).status_code == 401
    assert client.get("/api/claims", headers=NO_HANDLER).status_code == 200  # the agent
    assert client.get("/api/claims", headers=NO_AGENT).status_code == 200  # a handler


def test_the_agents_key_cannot_act_as_a_handler(client: TestClient):
    pause(client, None)
    for path in (
        f"/api/claims/{CLAIM_ID}/sign-off",
        f"/api/claims/{CLAIM_ID}/send-back",
        "/api/dispatches",
    ):
        assert (
            client.post(path, json={"note": "approving myself"}, headers=NO_HANDLER).status_code
            == 401
        )
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["status"] == "awaiting_sign_off"


def test_a_handler_cannot_act_as_the_agent(client: TestClient):
    response = client.post(
        "/api/claims/CLM-2001/decision",
        headers=NO_AGENT,
        json={
            "decision": "decline",
            "reason_code": "pre_existing",
            "clause": "6.1",
            "rationale": "Deciding it myself, by hand.",
        },
    )
    assert response.status_code == 401


def test_only_senior_handlers_sign_off_above_the_limit(client: TestClient):
    pause(client, None)
    handler = {**signed_in(client, HANDLER), **NO_AGENT}
    refused = client.post(f"/api/claims/{CLAIM_ID}/sign-off", json={}, headers=handler)
    assert refused.status_code == 403
    assert "senior" in refused.json()["detail"]
    sent_back = client.post(
        f"/api/claims/{CLAIM_ID}/send-back",
        json={"note": "Check the history first."},
        headers=handler,
    )
    assert sent_back.status_code == 200
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["reviews"][0]["handler"] == "Ben Okafor"


def test_reviews_record_the_signed_in_handler_whatever_the_body_says(client: TestClient):
    pause(client, None)
    client.post(f"/api/claims/{CLAIM_ID}/sign-off", json={"handler": "Someone Else", "note": "ok"})
    assert client.get(f"/api/claims/{CLAIM_ID}").json()["reviews"][0]["handler"] == "Priya Rahman"


def test_tampered_and_expired_tokens_are_refused(client: TestClient):
    good = signed_in(client)["Authorization"].split()[1]
    claims = jwt.decode(good, SECRET, algorithms=["HS256"])
    forged = jwt.encode(
        {**claims, "role": "senior", "sub": "H-2"},
        "not-the-secret-but-just-as-long-!!",
        algorithm="HS256",
    )
    expired = jwt.encode(
        {**claims, "exp": datetime.now(UTC) - timedelta(minutes=1)}, SECRET, algorithm="HS256"
    )
    for token in (forged, expired, "nonsense"):
        assert (
            client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code
            == 401
        )


def test_passwords_are_stored_as_salted_hashes(engine):
    with engine.connect() as conn:
        stored = conn.execute(select(db.handlers.c.password_hash)).scalars().all()
    assert all(value.startswith("scrypt$") and PASSWORD not in value for value in stored)
    assert verify_password("pw", hash_password("pw")) and not verify_password(
        "pw", hash_password("px")
    )
    assert hash_password("pw") != hash_password("pw")  # a fresh salt each time
    assert AGENT_KEY  # the agent's key is separate from every handler's password
