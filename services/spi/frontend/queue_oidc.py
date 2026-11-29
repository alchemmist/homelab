"""Native confidential OIDC for the SPI operator BFF; no proxy identities.

Only opaque, host-only session IDs reach the browser. Code/PKCE/client credentials
and tokens stay server-side. Sessions never outlive the verified ID token (5min
in Socrat); restart invalidates them. No email linking or local password login.
"""

import base64
import hashlib
import http.client
import http.cookies
import importlib.util
import json
import os
import secrets
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
import uuid
from collections.abc import Callable
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import IO, NoReturn, Protocol, Self, cast, override

JWT: ModuleType | None = None
if (
    importlib.util.find_spec("jwt") is not None
):  # PyJWT ships in the pinned release image.
    import jwt

    JWT = jwt


def pyjwt_error(source: ModuleType | None) -> type[Exception]:
    """Return the PyJWT base exception, or RuntimeError when PyJWT is absent."""
    if source is None:
        return RuntimeError
    declared = source.PyJWTError
    if not isinstance(declared, type) or not issubclass(declared, Exception):
        msg = "PyJWT does not expose an exception type"
        raise TypeError(msg)
    return declared


PYJWT_ERROR = pyjwt_error(JWT)
JWT_ERRORS: tuple[type[Exception], ...] = (
    PYJWT_ERROR,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
)

ORIGIN = "https://spi.socrat.alchemmist.xyz"
AUTH_ORIGIN = "https://auth.socrat.alchemmist.xyz"
ISSUER = AUTH_ORIGIN + "/application/o/spi-triage/"
CALLBACK = ORIGIN + "/oauth/callback"
SESSION_COOKIE = "__Host-spi-session"
STATE_COOKIE = "__Host-spi-state"
GROUPS = frozenset(
    ("homelab-owner", "homelab-platform-operator", "app-spi-triage-operator")
)
MAX_SESSIONS = 128

CREDENTIAL_PATH = Path("/oidc-client/credentials.json")
CREDENTIAL_FIELDS = frozenset(("client_id", "client_secret"))
CLIENT_ID_RANGE = (1, 256)
SECRET_RANGE = (32, 2048)
CREDENTIAL_BYTES = 8192
CREDENTIAL_READ_BYTES = 8193
ROOT_UID = 0
MODE_GROUP_EXECUTE = 0o027
MODE_GROUP_READ = 0o040

COOKIE_BYTES = 8192
COOKIE_SEPARATOR = "="
COOKIE_VALUE_BYTES = 64
NAME_VALUE_PARTS = 2
OPAQUE_LENGTH = 43
OPAQUE_ALPHABET = "_-"
STATE_TTL_SECONDS = 300
MAX_PARAM_BYTES = 4096
MAX_PARAM_FIELDS = 8
CODE_RANGE = (1, 2048)
SINGLE_VALUE = 1
LIFETIME_MINIMUM = 0
ID_TOKEN_BYTES = 16384
JWKS_KEYS = 16
SINGLE_MATCH = 1
MODULUS_BITS = 2048
SINGLE_AUDIENCE = 1
TOKEN_LIFETIME_SECONDS = 360
REQUIRED_CLAIMS = ("iss", "aud", "sub", "exp", "iat", "nonce")
SESSION_TTL_SECONDS = 300
SESSION_TTL_FLOOR = 0

RESPONSE_BYTES = 65536
RESPONSE_READ_BYTES = 65537
REQUEST_TIMEOUT_SECONDS = 5
OUTBOUND_SLOTS = 4
HTTP_OK = 200
HTTP_REDIRECT = 302
REJECTED_CODES = frozenset((400, 401, 403))

POST_GRANT = "POST"
INFO_READ = "GET"
FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
ACCEPT_JSON = {"Accept": "application/json"}
GRANT_TYPE = "authorization_code"
RESPONSE_TYPE = "code"

AUTHORIZATION_ENDPOINT = AUTH_ORIGIN + "/application/o/authorize/"
TOKEN_ENDPOINT = AUTH_ORIGIN + "/application/o/token/"
JWKS_URI = ISSUER + "jwks/"
ALGORITHM = "RS256"
CODE_CHALLENGE_METHOD = "S256"
TOKEN_AUTH_METHOD = "client_secret_post"
PKCE_TOKENS = 4
OAUTH_SCOPE = "openid groups"
RSA_KEY_TYPE = "RSA"
SIGNATURE_USE = "sig"

Request = Callable[[str, str, "bytes | None"], dict[str, object]]
Claims = dict[str, object]
Record = dict[str, object]


class Rejected(Exception):
    """The browser supplied a callback or token this relying party cannot trust."""


class Unavailable(Exception):
    """The identity provider could not be verified, so no decision was made."""


class Transport(Protocol):
    """Fetch one fixed endpoint; the third argument carries an encoded payload."""

    def __call__(self, method: str, url: str, data: bytes | None = None) -> Claims:
        """Return the decoded JSON object for one bounded request."""
        raise NotImplementedError


def cookie(name: str, value: str = "", age: int = 0) -> str:
    """Render one host-only secure cookie line; zero age clears it."""
    return f"{name}={value}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={age}"


def cookie_value(headers: Message, name: str) -> str | None:
    """Return the single verified opaque value for a cookie name, if there is one."""
    values = headers.get_all("Cookie", [])
    if len(values) != SINGLE_VALUE or len(values[0]) > COOKIE_BYTES:
        return None
    # Reject duplicate security cookies, rather than letting a parser choose one.
    pairs = [
        part.strip().split(COOKIE_SEPARATOR, NAME_VALUE_PARTS)
        for part in values[0].split(";")
    ]
    present = [pair[0] for pair in pairs]
    if present.count(name) != SINGLE_VALUE:
        return None
    try:
        parsed = http.cookies.SimpleCookie(values[0])
        value = parsed[name].value
    except (KeyError, http.cookies.CookieError):
        return None
    return (
        value
        if len(value) == OPAQUE_LENGTH
        and value.isascii()
        and all(char.isalnum() or char in OPAQUE_ALPHABET for char in value)
        else None
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Opener handler that refuses every redirect."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> NoReturn:
        """Refuse redirects so a hostile IdP never steers a credential POST."""
        del req, fp, code, msg, headers, newurl
        error = "OIDC redirect refused"
        raise urllib.error.HTTPError(
            url=CALLBACK, code=HTTP_REDIRECT, msg=error, hdrs=Message(), fp=BytesIO()
        )


class OIDC:
    """Confidential PKCE relying party with bounded server-side opaque sessions."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        clock: Callable[[], float] = time.time,
        request: Request | None = None,
    ) -> None:
        """Bind one fixed-issuer relying party and its in-memory session state."""
        if not CLIENT_ID_RANGE[0] <= len(client_id) <= CLIENT_ID_RANGE[1]:
            msg = "invalid OIDC client"
            raise ValueError(msg)
        if not SECRET_RANGE[0] <= len(client_secret) <= SECRET_RANGE[1]:
            msg = "invalid OIDC credential"
            raise ValueError(msg)
        self.client_id, self.client_secret = client_id, client_secret
        self.clock = clock
        self.request = request or self._request
        self.fetch = cast("Transport", self.request)
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(OUTBOUND_SLOTS)
        self.pending: dict[str, Record] = {}
        self.sessions: dict[str, Record] = {}
        self.metadata: dict[str, str] | None = None
        self.metadata_until = 0.0
        self.http = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )

    @classmethod
    def from_file(cls) -> Self:
        """Load the fixed credentials file only when its permissions are safe."""
        with CREDENTIAL_PATH.open("rb") as stream:
            info = os.fstat(stream.fileno())
            group_readable = info.st_mode & MODE_GROUP_READ
            owners = (ROOT_UID, os.getuid())
            file_group = (os.getgid(), *os.getgroups())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & MODE_GROUP_EXECUTE
                or info.st_uid not in owners
                or info.st_size > CREDENTIAL_BYTES
                or (group_readable and info.st_gid not in file_group)
            ):
                msg = "invalid OIDC credential permissions"
                raise ValueError(msg)
            raw = stream.read(CREDENTIAL_READ_BYTES)
        value = json.loads(raw)
        if set(value) != CREDENTIAL_FIELDS:
            msg = "invalid OIDC credential fields"
            raise ValueError(msg)
        return cls(**value)

    def _request(self, method: str, url: str, data: bytes | None = None) -> Claims:
        """Fetch one fixed metadata-derived endpoint with a hard response bound."""
        # Endpoints are fixed by discovery() below, never caller/token supplied.
        headers: dict[str, str] = dict(ACCEPT_JSON)
        if data is not None:
            headers["Content-Type"] = FORM_CONTENT_TYPE
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.http.open(req, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                if response.status != HTTP_OK:
                    raise Unavailable
                raw = response.read(RESPONSE_READ_BYTES)
            if len(raw) > RESPONSE_BYTES:
                raise Unavailable
            return cast("Claims", json.loads(raw))
        except urllib.error.HTTPError as error:
            error.close()
            # Never retry an ambiguous token exchange or expose IdP responses.
            if method == POST_GRANT and error.code in REJECTED_CODES:
                raise Rejected from None
            raise Unavailable from None
        except (OSError, ValueError, urllib.error.URLError):
            raise Unavailable from None

    def discovery(self) -> dict[str, str]:
        """Return the pinned discovery document, refusing any endpoint drift."""
        with self.lock:
            if self.metadata is not None and self.metadata_until > self.clock():
                return dict(self.metadata)
        data = self.fetch(INFO_READ, ISSUER + ".well-known/openid-configuration")
        required = {
            "issuer": ISSUER,
            "authorization_endpoint": AUTHORIZATION_ENDPOINT,
            "token_endpoint": TOKEN_ENDPOINT,
            "jwks_uri": JWKS_URI,
        }
        if any(data.get(key) != value for key, value in required.items()):
            raise Unavailable
        methods = cast("list[str]", data.get("code_challenge_methods_supported", []))
        signing = cast(
            "list[str]", data.get("id_token_signing_alg_values_supported", [])
        )
        auth_methods = cast(
            "list[str]", data.get("token_endpoint_auth_methods_supported", [])
        )
        if (
            CODE_CHALLENGE_METHOD not in methods
            or ALGORITHM not in signing
            or TOKEN_AUTH_METHOD not in auth_methods
        ):
            raise Unavailable
        with self.lock:
            self.metadata = required
            self.metadata_until = self.clock() + STATE_TTL_SECONDS
        return dict(required)

    def _prune(self) -> None:
        """Drop pending flows and sessions whose expiry has passed."""
        now = self.clock()

        def live(entry: Record) -> bool:
            """Report whether one record is still unexpired."""
            return cast("float", entry["until"]) > now

        self.pending = {
            key: value for key, value in self.pending.items() if live(value)
        }
        self.sessions = {
            key: value for key, value in self.sessions.items() if live(value)
        }

    def begin(self) -> tuple[str, str]:
        """Start one PKCE flow and return its target plus the state cookie."""
        if not self.slots.acquire(blocking=False):
            raise Unavailable
        try:
            metadata = self.discovery()
        finally:
            self.slots.release()
        state, binding, nonce, verifier = (
            secrets.token_urlsafe(32) for _ in range(PKCE_TOKENS)
        )
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        with self.lock:
            self._prune()
            if len(self.pending) >= MAX_SESSIONS:
                raise Unavailable
            self.pending[state] = {
                "binding": binding,
                "nonce": nonce,
                "verifier": verifier,
                "until": self.clock() + STATE_TTL_SECONDS,
            }
        query = urllib.parse.urlencode(
            {
                "response_type": RESPONSE_TYPE,
                "client_id": self.client_id,
                "redirect_uri": CALLBACK,
                "scope": OAUTH_SCOPE,
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": CODE_CHALLENGE_METHOD,
            }
        )
        return (
            metadata["authorization_endpoint"] + "?" + query,
            cookie(STATE_COOKIE, binding, STATE_TTL_SECONDS),
        )

    def finish(self, query: str, headers: Message) -> str:
        """Exchange one verified callback for a session and return its cookie."""
        if len(query) > MAX_PARAM_BYTES:
            raise Rejected
        try:
            params = urllib.parse.parse_qs(
                query, strict_parsing=True, max_num_fields=MAX_PARAM_FIELDS
            )
        except ValueError:
            raise Rejected from None
        if (
            not {"code", "state"} <= set(params)
            or set(params) - {"code", "state", "iss"}
            or any(len(values) != SINGLE_VALUE for values in params.values())
            or ("iss" in params and params["iss"] != [ISSUER])
        ):
            raise Rejected
        code, state = params["code"][0], params["state"][0]
        if (
            not CODE_RANGE[0] <= len(code) <= CODE_RANGE[1]
            or len(state) != OPAQUE_LENGTH
        ):
            raise Rejected
        binding = cookie_value(headers, STATE_COOKIE)
        with self.lock:
            self._prune()
            pending = self.pending.get(state)
            if (
                not pending
                or not binding
                or not secrets.compare_digest(binding, cast("str", pending["binding"]))
            ):
                raise Rejected
            # A code/state gets one attempt even on ambiguous upstream failure.
            del self.pending[state]
        if not self.slots.acquire(blocking=False):
            raise Unavailable
        try:
            metadata = self.discovery()
            data = urllib.parse.urlencode(
                {
                    "grant_type": GRANT_TYPE,
                    "code": code,
                    "redirect_uri": CALLBACK,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code_verifier": cast("str", pending["verifier"]),
                }
            ).encode()
            tokens = self.request(POST_GRANT, metadata["token_endpoint"], data)
            token = tokens.get("id_token")
            if not isinstance(token, str) or len(token) > ID_TOKEN_BYTES:
                raise Rejected
            keys = self.fetch(INFO_READ, metadata["jwks_uri"])
            claims = self.verify(token, keys, cast("str", pending["nonce"]))
        finally:
            self.slots.release()
        identity = secrets.token_urlsafe(32)
        expiry = cast("float", claims["exp"])
        session_expiry = min(expiry, self.clock() + SESSION_TTL_SECONDS)
        remaining = max(
            SESSION_TTL_FLOOR, int(min(expiry - self.clock(), SESSION_TTL_SECONDS))
        )
        with self.lock:
            self._prune()
            if len(self.sessions) >= MAX_SESSIONS:
                raise Unavailable
            self.sessions[identity] = {"sub": claims["sub"], "until": session_expiry}
        return cookie(SESSION_COOKIE, identity, remaining)

    def verify(self, token: str, keys: Claims, nonce: str) -> Claims:
        """Verify one ID token against the pinned issuer and return its claims."""
        library = JWT
        if library is None:
            raise Unavailable
        try:
            header = cast("Claims", library.get_unverified_header(token))
            key_id = header.get("kid")
            if header.get("alg") != ALGORITHM or not isinstance(key_id, str):
                raise Rejected
            rows = keys.get("keys")
            if not isinstance(rows, list) or len(rows) > JWKS_KEYS:
                raise Rejected
            matches = [
                row
                for row in rows
                if row.get("kid") == key_id
                and row.get("kty") == RSA_KEY_TYPE
                and row.get("use", SIGNATURE_USE) == SIGNATURE_USE
                and row.get("alg", ALGORITHM) == ALGORITHM
            ]
            if len(matches) != SINGLE_MATCH:
                raise Rejected
            key = library.PyJWK.from_dict(matches[0], algorithm=ALGORITHM).key
            if key.key_size < MODULUS_BITS:
                raise Rejected
            claims = cast(
                "Claims",
                library.decode(
                    token,
                    key,
                    algorithms=[ALGORITHM],
                    issuer=ISSUER,
                    audience=self.client_id,
                    options={"require": list(REQUIRED_CLAIMS)},
                ),
            )
            groups = claims.get("groups")
            audience = claims.get("aud")
            declared_at = claims["iat"]
            expires_at = claims["exp"]
            if not isinstance(declared_at, int) or not isinstance(expires_at, int):
                raise Rejected
            if (
                not isinstance(claims["nonce"], str)
                or not secrets.compare_digest(claims["nonce"], nonce)
                or claims.get("azp", self.client_id) != self.client_id
                or (
                    isinstance(audience, list)
                    and len(audience) > SINGLE_AUDIENCE
                    and claims.get("azp") != self.client_id
                )
                or str(uuid.UUID(cast("str", claims["sub"]))) != claims["sub"]
                or not LIFETIME_MINIMUM
                < expires_at - declared_at
                <= TOKEN_LIFETIME_SECONDS
                or not isinstance(groups, list)
                or not all(isinstance(group, str) for group in groups)
                or not GROUPS.intersection(groups)
            ):
                raise Rejected
            return claims
        except JWT_ERRORS:
            raise Rejected from None

    def authorized(self, headers: Message) -> bool:
        """Report whether the request carries a live session cookie."""
        identity = cookie_value(headers, SESSION_COOKIE)
        with self.lock:
            self._prune()
            return bool(identity and identity in self.sessions)

    def logout(self, headers: Message) -> str:
        """Drop the caller's session and return the clearing cookie."""
        identity = cookie_value(headers, SESSION_COOKIE)
        with self.lock:
            if identity is not None:
                self.sessions.pop(identity, None)
        return cookie(SESSION_COOKIE)
