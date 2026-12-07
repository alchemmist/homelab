"""Optional native OIDC. Authlib validates code/PKCE, nonce and signed ID tokens.

Local account adoption is explicit issuer+subject -> user ID, never email/name.
When enabled, legacy passwords and pre-migration sessions are owner-only.
"""

import json
import os
import secrets
import time
from typing import TYPE_CHECKING, Protocol, cast

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

if TYPE_CHECKING:
    import sqlite3
    from contextlib import AbstractContextManager

    from fastapi import FastAPI

MAX_SUBJECT_LENGTH = 512
SESSION_SECRET_BYTES = 32


class WikiStore(Protocol):
    """Minimal storage facade needed by the OIDC flows."""

    oidc_enabled: bool
    local_owners: "set[str]"
    lock: "AbstractContextManager[None]"
    session_seconds: int

    def validate(self, username: str, password: str, role: str) -> object:
        """Verify credentials; ties into the legacy account store."""
        ...

    def connect(self) -> "sqlite3.Connection":
        """Open one storage connection as a context manager."""
        ...

    def digest(self, token: str) -> str:
        """Return the storage-side digest of a session token."""
        ...


def configure_store(store: "WikiStore") -> None:
    """Install OIDC config; verify emergency owners exist before enabling."""
    store.oidc_enabled = bool(os.getenv("WIKI_OIDC_ISSUER"))
    store.local_owners = set(json.loads(os.getenv("WIKI_OIDC_LOCAL_OWNER_IDS", "[]")))
    if not store.oidc_enabled:
        return
    if not store.local_owners:
        message = "OIDC requires explicit local emergency owner IDs"
        raise RuntimeError(message)
    with store.connect() as db:
        for user_id in store.local_owners:
            row = db.execute("SELECT role,disabled FROM users WHERE id=?", (user_id,)).fetchone()
            if not row or row["role"] != "admin" or row["disabled"]:
                message = "Emergency owner must be an existing active administrator"
                raise RuntimeError(message)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS oidc_accounts (
                issuer TEXT NOT NULL, subject TEXT NOT NULL,
                user_id TEXT NOT NULL UNIQUE REFERENCES users(id),
                PRIMARY KEY (issuer,subject)
            );
            CREATE TABLE IF NOT EXISTS oidc_sessions (
                token TEXT PRIMARY KEY REFERENCES sessions(token) ON DELETE CASCADE
            );
        """)


def binding_user_id(
    db: object, issuer: str, subject: str, links: dict[str, str]
) -> tuple[object, str | None]:
    """Resolve the reviewed binding for an issuer+subject pair."""
    binding = cast(
        "sqlite3.Row | None",
        cast("sqlite3.Connection", db)
        .execute(
            "SELECT user_id FROM oidc_accounts WHERE issuer=? AND subject=?", (issuer, subject)
        )
        .fetchone(),
    )
    user_id = binding["user_id"] if binding else links.get(subject)
    if binding and subject in links and links[subject] != user_id:
        raise HTTPException(409, "Reviewed identity mapping differs")
    return binding, user_id


def create_account(store: "WikiStore", db: object, username: str, role: str) -> str:
    """Create a placeholder-strength local account for a federated identity."""
    from auth import PASSWORD_HASHER

    store.validate(username, secrets.token_urlsafe(32), role)
    if (
        cast("sqlite3.Connection", db)
        .execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (username,))
        .fetchone()
    ):
        raise HTTPException(409, "Account exists; explicit identity linking required")
    user_id = secrets.token_hex(16)
    cast("sqlite3.Connection", db).execute(
        "INSERT INTO users VALUES (?, ?, ?, ?, 0)",
        (user_id, username, PASSWORD_HASHER.hash(secrets.token_urlsafe(48)), role),
    )
    return user_id


def external_login(
    store: "WikiStore",
    issuer: str,
    subject: object,
    username: str,
    role: str,
    links: "dict[str, str]",
) -> str:
    """Adopt a reviewed federated identity into a wiki session.

    No unreviewed subject may acquire the local owner's identity.
    """
    if not subject or not isinstance(subject, str) or len(subject) > MAX_SUBJECT_LENGTH:
        raise HTTPException(403, "Invalid identity subject")
    if role not in ("reader", "editor", "admin"):
        raise HTTPException(403, "No admitted role")
    with store.lock, store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        binding, user_id = binding_user_id(db, issuer, subject, links)
        if not user_id:
            user_id = create_account(store, db, username, role)
        row = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or row["disabled"]:
            raise HTTPException(403, "Account is not active")
        if user_id in store.local_owners and links.get(subject) != user_id:
            raise HTTPException(403, "Owner requires an explicit subject mapping")
        if not binding:
            other = db.execute("SELECT 1 FROM oidc_accounts WHERE user_id=?", (user_id,)).fetchone()
            if other:
                raise HTTPException(409, "Account already linked to another subject")
            db.execute("INSERT INTO oidc_accounts VALUES (?,?,?)", (issuer, subject, user_id))
        if row["role"] != role:
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            db.execute("DELETE FROM api_tokens WHERE user_id=?", (user_id,))
            db.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        digest = store.digest(token)
        db.execute(
            "INSERT INTO sessions VALUES (?,?,?,?)",
            (digest, user_id, csrf, time.time() + store.session_seconds),
        )
        db.execute("INSERT INTO oidc_sessions VALUES (?)", (digest,))
        return token


def request_role(
    claims: object, issuer: str, groups: dict[str, str], overrides: dict[str, str]
) -> str:
    """Validate claims and map group membership to an application role.

    Authlib validates signature, exp, aud and nonce; this still pins
    the issuer and subject.
    """
    claims_dict = cast("dict[str, object]", claims)
    if not claims_dict or claims_dict.get("iss") != issuer or not claims_dict.get("sub"):
        message = "Invalid ID token"
        raise ValueError(message)
    membership = claims_dict.get("groups", [])
    if not isinstance(membership, list) or not all(isinstance(g, str) for g in membership):
        message = "Invalid groups claim"
        raise ValueError(message)
    admitted = [groups[g] for g in cast("list[str]", membership) if g in groups]
    if not admitted:
        message = "Application membership required"
        raise HTTPException(403, message)
    role = max(admitted, key=("reader", "editor", "admin").index)
    return overrides.get(cast("str", claims_dict["sub"]), role)


def install_oidc(
    app: "FastAPI",
    store: "WikiStore",
    origin: str,
    prefix: str,
    cookie_path: str,
    session_seconds: int,
) -> None:
    """Mount the OIDC routes onto the given FastAPI application.

    Failures never surface codes, JWTs, credentials or provider
    exception URLs: the cause stays on the 401 path and FastAPI
    answers with JSON only.
    """
    from authlib.integrations.starlette_client import OAuth
    from starlette.middleware.sessions import SessionMiddleware

    issuer = os.environ["WIKI_OIDC_ISSUER"]
    if not issuer.startswith("https://") or "?" in issuer or "#" in issuer:
        message = "OIDC issuer must be a fixed HTTPS URL"
        raise RuntimeError(message)
    secret = os.environ["WIKI_OIDC_SESSION_SECRET"]
    if len(secret) < SESSION_SECRET_BYTES:
        message = "OIDC state signing key is too short"
        raise RuntimeError(message)
    groups = json.loads(os.environ["WIKI_OIDC_GROUP_ROLES"])
    links = json.loads(os.getenv("WIKI_OIDC_LINKS", "{}"))
    overrides = json.loads(os.getenv("WIKI_OIDC_SUBJECT_ROLES", "{}"))
    if any(r not in ("reader", "editor", "admin") for r in [*groups.values(), *overrides.values()]):
        message = "Unsupported OIDC role"
        raise RuntimeError(message)
    oauth = OAuth()
    client = oauth.register(
        "wiki",
        client_id=os.environ["WIKI_OIDC_CLIENT_ID"],
        client_secret=os.environ["WIKI_OIDC_CLIENT_SECRET"],
        server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid profile email groups", "code_challenge_method": "S256"},
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie="wiki_oidc_state",
        max_age=600,
        same_site="lax",
        https_only=True,
        path=cookie_path,
    )

    @app.get("/api/auth/oidc/login")
    async def start(request: Request) -> "RedirectResponse":
        """Redirect the browser to the provider with PKCE state."""
        response = await client.authorize_redirect(
            request, origin + prefix + "/api/auth/oidc/callback"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/auth/oidc/callback")
    async def callback(request: Request) -> "RedirectResponse":
        """Exchange the authorization code and open the wiki session."""
        try:
            token = await client.authorize_access_token(request)
            claims = cast("dict[str, object]", token.get("userinfo"))
            role = request_role(claims, issuer, groups, overrides)
            raw = external_login(
                store,
                issuer,
                claims["sub"],
                cast("str", claims.get("preferred_username", "")),
                role,
                links,
            )
        except HTTPException:
            raise
        except Exception as error:
            raise HTTPException(401, "OIDC verification failed") from error
        request.session.clear()
        response = RedirectResponse(
            prefix + "/admin",
            status_code=303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
        response.set_cookie(
            "wiki_session",
            raw,
            max_age=session_seconds,
            httponly=True,
            secure=True,
            samesite="lax",
            path=cookie_path,
        )
        return response
