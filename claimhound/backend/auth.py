"""Handlers sign in with an email and password and get a signed token that says who they are and their
role. Only senior handlers can sign off payouts above the approval limit."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import cache

import jwt
from pydantic import BaseModel
from sqlalchemy import Connection, select

from claimhound.backend import db

TOKEN_HOURS = 12


class Role(StrEnum):
    HANDLER = "handler"
    SENIOR = "senior"  # may sign off payouts above the approval limit


class Handler(BaseModel):
    id: str
    name: str
    email: str
    role: Role

    @property
    def can_sign_off(self) -> bool:
        return self.role == Role.SENIOR


class SignIn(BaseModel):
    email: str
    password: str


class Session(BaseModel):
    token: str
    handler: Handler


class AuthError(Exception):
    pass


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    candidate = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(candidate, base64.b64decode(digest))


def sign_in(conn: Connection, credentials: SignIn, secret: str) -> Session:
    row = conn.execute(
        select(db.handlers).where(db.handlers.c.email == credentials.email.strip().lower())
    ).first()
    if row is None or not verify_password(credentials.password, row.password_hash):
        raise AuthError("That email and password don't match a claims handler.")
    handler = Handler(id=row.id, name=row.name, email=row.email, role=Role(row.role))
    expires = datetime.now(UTC) + timedelta(hours=TOKEN_HOURS)
    token = jwt.encode(
        {
            "sub": handler.id,
            "name": handler.name,
            "email": handler.email,
            "role": handler.role,
            "exp": expires,
        },
        secret,
        algorithm="HS256",
    )
    return Session(token=token, handler=handler)


def handler_from_token(token: str, secret: str) -> Handler:
    try:
        claims = jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.PyJWTError as error:
        raise AuthError("Sign in again: your session has expired or is not valid.") from error
    return Handler(
        id=claims["sub"], name=claims["name"], email=claims["email"], role=claims["role"]
    )


HANDLERS = [
    ("H-1", "Priya Rahman", "priya.rahman@kibblemutual.example", Role.SENIOR),
    ("H-2", "Ben Okafor", "ben.okafor@kibblemutual.example", Role.HANDLER),
    ("H-3", "Hana Mensah", "hana.mensah@kibblemutual.example", Role.HANDLER),
]


def seed_handlers(conn: Connection, password: str) -> None:
    hashed = _seed_hash(password)
    conn.execute(
        db.handlers.insert(),
        [
            {"id": id_, "name": name, "email": email, "role": role.value, "password_hash": hashed}
            for id_, name, email, role in HANDLERS
        ],
    )


@cache
def _seed_hash(password: str) -> str:
    """The demo handlers share one password, so hash it once (scrypt is deliberately slow)."""
    return hash_password(password)
