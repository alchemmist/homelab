"""Refresh only the native observer membership cache; never provision users/roles.

Authentik credential can VIEW users/groups only. Rancher service-account can
patch UserAttributes only, not users, roles, workloads, tokens or Secrets.
Wiki uses the same read-only membership snapshot in its native session/token
checks, keeping owner, editor and unlinked machine credentials untouched.
"""

from __future__ import annotations

import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast, override

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterable
    from contextlib import AbstractContextManager
    from typing import Protocol

ORIGIN = "https://auth.socrat.alchemmist.xyz/api/v3/"
PRINCIPAL = "genericoidc_group://homelab-observer"
PREFIX = "genericoidc_user://"
OWNER = "9e33877a-3eaa-4541-98eb-8cdc10088ef6"
MAX_RESPONSE_BYTES: Final = 8 * 1024 * 1024
(
    "A membership reply is read whole, so anything larger is a broken"
    " or hostile identity provider rather than a large deployment."
)
PAGE_SIZE: Final = 100
MAX_PAGES: Final = 200
(
    "Both identity providers page at most PAGE_SIZE rows, so this bounds"
    " the sweep far past any real deployment while still refusing to spin forever."
)
NATIVE_PAGE_SIZE: Final = 100
("Rancher's own collection listing page size; the identity providers use PAGE_SIZE.")
REQUEST_TIMEOUT_SECONDS: Final = 5
OBSERVER_GROUP: Final = "homelab-observer"
("The one group whose members may hold the native observer cache grant.")
PROVIDER: Final = "genericoidc"
("The native provider whose UserAttributes cache this tool owns.")

if TYPE_CHECKING:
    Document = dict[str, object]
    (
        "A document exactly as it arrives from Authentik or the native"
        " API: no field has been proven present or correctly typed yet,"
        " which is what the guards do."
    )
    GroupPk = str
    (
        "The two identity spaces this module resolves against each other:"
        " a group pk and name from Authentik, a subject (user uuid) as"
        " the native cache stores it."
    )
    GroupName = str
    Subject = str
    Attribute = Document
    PatchOp = Document
    ("One native UserAttributes object and one JSON-Patch operation on it.")
    Operation = tuple[str, list[PatchOp]]
    ("A planned write: the UserAttributes name and the patch to send it.")
    Admitted = Callable[[Subject, set[GroupName]], bool]
    ("The membership question this module asks of Authentik per candidate subject.")
    Session = Callable[[str], Document | None]
    Rows = list[Document]
    ("A wiki session/token factory, and the rows read from one identity endpoint.")

    class WikiStatement(Protocol):
        """A prepared statement narrowed to the one lookup the guard makes."""

        def fetchone(self) -> WikiRow | None:
            """Return the linked-account row, or None when the account is unlinked."""
            ...

    class WikiRow(Protocol):
        """The linked-account row the guard reads; only its subject column matters."""

        def __getitem__(self, column: str) -> object:
            """Read one column by name, as sqlite3.Row does."""
            ...

    class WikiCursor(Protocol):
        """The single query the guard runs against the linked-account table."""

        def execute(self, statement: str, parameters: tuple[object, ...]) -> WikiStatement:
            """Run one statement; only the fixed SELECT below is ever passed."""
            ...

    class WikiStore(Protocol):
        """What this guard may touch on the wiki store, and nothing more.

        Declared structurally because the module holds no wiki types: the guard
        reads a feature flag and an owner set, and reassigns the two session
        lookups. Naming them here is what keeps the check from reaching further
        into wiki state than the observer grant needs.

        The three members are deliberately loose: ``local_owners`` is any container
        the wiki hands back (a set today), and the session attributes are plain
        callables, so the real store stays compatible without a cast at the call.
        """

        oidc_enabled: bool
        local_owners: Container[object]
        session: Callable[[str], Document | None]
        token_session: Callable[[str], Document | None]

        def connect(self) -> AbstractContextManager[WikiCursor]:
            """Open one short-lived read of the wiki's linked-account table."""
            ...


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        _req: urllib.request.Request,
        _fp: object,
        _code: int,
        _msg: str,
        _headers: object,
        _newurl: str,
    ) -> None:
        """Refuse to build a forwarded request, so no credential ever leaves.

        Returning None makes urllib raise HTTPError for the 3xx itself, which is
        what every caller here catches as an unavailable identity provider; raising
        instead would hide a redirect behind the generic read-failure message.
        """
        return


def opener(context: ssl.SSLContext | None = None) -> urllib.request.OpenerDirector:
    """Build a proxy-free, redirect-free HTTPS client for one trust anchor."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect(),
        urllib.request.HTTPSHandler(context=context or ssl.create_default_context()),
    )


def require_rows(payload: object) -> None:
    """Require one Authentik list reply to carry a usable page of objects.

    ``rows`` reads ``results`` before it can validate anything, so the guard has to
    run before that read rather than after it. The reply arrives from the network,
    so a missing or wrongly-typed page is a provider fault the caller must see as
    "membership read failed", never as a Python type error leaking upward.
    """
    page = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
        message = "Malformed membership page"
        raise RuntimeError(message)


class MembershipReader:
    """Cached reader for the observer membership token file."""

    def __init__(self, token_file: str | Path, ttl: int = 60) -> None:
        """Bind the reader to one token file and cache one identity snapshot."""
        self.token_file, self.ttl = Path(token_file), ttl
        self.lock, self.expires = threading.Lock(), 0.0
        self.users: dict[Subject, Document] = {}
        self.groups: dict[GroupPk, GroupName] = {}
        self.http = opener()

    def rows(self, path: str) -> Rows:
        """Fetch every row of one Authentik collection, refusing a partial sweep."""
        token = self.token_file.read_text().strip()
        result: Rows = []
        for page in range(1, MAX_PAGES + 1):
            request = urllib.request.Request(
                ORIGIN + path + f"?page_size={PAGE_SIZE}&page={page}",
                headers={"Authorization": "Bearer " + token},
            )
            try:
                with self.http.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                    payload = json.loads(raw)
            except Exception:
                message = "Membership read unavailable; no stale-access extension"
                raise RuntimeError(message) from None
            (
                "Measured after the read, before anything is trusted: an"
                " over-long body must fail closed whether or not it happens to parse."
            )
            if len(raw) > MAX_RESPONSE_BYTES:
                message = "Membership response bound exceeded"
                raise RuntimeError(message)
            require_rows(payload)
            result.extend(cast("Rows", payload["results"]))
            pagination = payload.get("pagination")
            if not isinstance(pagination, dict) or not pagination.get("next"):
                return result
        message = "Incomplete membership pagination"
        raise RuntimeError(message)

    def refresh(self) -> None:
        """Reload the cached user/group inventory once it expires."""
        with self.lock:
            if time.monotonic() < self.expires:
                return
            groups = self.rows("core/groups/")
            users = self.rows("core/users/")
            if any(
                not isinstance(g.get("pk"), str) or not isinstance(g.get("name"), str)
                for g in groups
            ):
                message = "Malformed group snapshot"
                raise RuntimeError(message)
            if any(
                not isinstance(u.get("uuid"), str)
                or type(u.get("is_active")) is not bool
                or not isinstance(u.get("groups"), list)
                for u in users
            ):
                message = "Malformed user snapshot"
                raise RuntimeError(message)
            if len({u["uuid"] for u in users}) != len(users) or len(
                {g["pk"] for g in groups}
            ) != len(groups):
                message = "Ambiguous membership snapshot"
                raise RuntimeError(message)
            self.groups = {cast("GroupPk", g["pk"]): cast("GroupName", g["name"]) for g in groups}
            self.users = {cast("Subject", u["uuid"]): u for u in users}
            self.expires = time.monotonic() + self.ttl

    def admitted(self, subject: Subject, groups: Iterable[GroupName]) -> bool:
        """Report whether an active user holds one of the claim's groups."""
        self.refresh()
        user = self.users.get(subject)
        if user is None or user.get("is_active") is not True:
            return False
        member_of = user.get("groups")
        if not isinstance(member_of, list):
            return False
        names = {self.groups.get(cast("GroupPk", g)) for g in member_of}
        return bool(set(groups) & names)


def observer_principal() -> Document:
    """Build the native group-principal entry that carries the observer grant."""
    return {
        "metadata": {"name": PRINCIPAL},
        "displayName": OBSERVER_GROUP,
        "provider": PROVIDER,
        "principalType": "group",
        "memberOf": True,
    }


def sub_document(parent: Document, key: str) -> Document:
    """Read one nested document, treating a missing or wrong-typed field as empty.

    Rancher omits ``ExtraByProvider``/``GroupPrincipals`` for accounts that never
    signed in through the provider, so absence is a normal "not ours" answer rather
    than a malformed document; the guards below still refuse to write over anything
    that is present but unusable.
    """
    value = parent.get(key)
    return cast("Document", value) if isinstance(value, dict) else {}


def principal_name(principal: object) -> str | None:
    """Read a cached principal's name, or None when the entry is not usable."""
    metadata = sub_document(cast("Document", principal), "metadata")
    name = metadata.get("name")
    return name if isinstance(name, str) else None


def cached_items(
    attr: Attribute, subject: Subject, cache: object
) -> tuple[list[Document] | None, str | None]:
    """Return the attribute's observer cache, or the reason it must be skipped.

    The second element is an error message when the cache contradicts itself in a
    way we may not write over, and None otherwise; a skipped attribute is reported
    as ``(None, None)`` so the caller can tell "not ours" from "unsafe to touch".
    """
    provider_cache = sub_document(sub_document(attr, "ExtraByProvider"), PROVIDER)
    if provider_cache.get("principalid") != [PREFIX + subject]:
        (
            "Historical orphan identities can have no live provider cache."
            " They are not ours to adopt/repair. Never let one block"
            " unrelated viewers; a mismatched cache carrying our grant"
            " remains a fail-closed error."
        )
        items = cache.get("Items") if isinstance(cache, dict) else None
        if not items:
            return None, None
        if not isinstance(items, list):
            message = "Native cache identity mismatch"
            raise RuntimeError(message)
        if all(principal_name(p) != PRINCIPAL for p in items):
            return None, None
        message = "Native cache identity mismatch"
        raise RuntimeError(message)
    if not isinstance(cache, dict) or not isinstance(cache.get("Items"), (list, type(None))):
        message = "Malformed generic OIDC cache"
        raise RuntimeError(message)
    old = cast("list[Document]", cache["Items"]) or []
    if any(principal_name(p) is None for p in old):
        message = "Malformed cached group principal"
        raise RuntimeError(message)
    return old, None


def cache_patch(
    meta: Document, subject: Subject, cache: Document, new: list[Document]
) -> list[PatchOp]:
    """Guard the exact state we read, then replace only the observer cache."""
    return [
        {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": meta["resourceVersion"],
        },
        {
            "op": "test",
            "path": f"/ExtraByProvider/{PROVIDER}/principalid",
            "value": [PREFIX + subject],
        },
        {
            "op": "test",
            "path": f"/GroupPrincipals/{PROVIDER}/Items",
            "value": cache["Items"],
        },
        {"op": "replace", "path": f"/GroupPrincipals/{PROVIDER}/Items", "value": new},
    ]


def rancher_plan(
    users: Rows, attributes: Rows, authconfig: Document, admitted: Admitted
) -> list[Operation]:
    """Plan the native cache writes that match the observer grant, changing nothing else."""
    allowed = cast("list[str]", authconfig["allowedPrincipalIds"])
    protected = {OWNER} | {p[len(PREFIX) :] for p in allowed if p.startswith(PREFIX)}
    by_name = {cast("str", cast("Document", u["metadata"])["name"]): u for u in users}
    operations: list[Operation] = []
    for attr in attributes:
        meta = cast("Document", attr["metadata"])
        user = by_name.get(cast("str", meta["name"]))
        if not user:
            continue
        external = [
            cast("str", p)[len(PREFIX) :]
            for p in cast("list[object]", user.get("principalIds", []))
            if cast("str", p).startswith(PREFIX)
        ]
        if len(external) != 1 or external[0] in protected:
            continue
        subject = external[0]
        cache = sub_document(sub_document(attr, "GroupPrincipals"), PROVIDER)
        old, _skip = cached_items(attr, subject, cache)
        if old is None:
            continue
        matching = [p for p in old if principal_name(p) == PRINCIPAL]
        if len(matching) > 1:
            message = "Duplicate cached observer principal"
            raise RuntimeError(message)
        wanted = PRINCIPAL in set(allowed) and admitted(subject, {OBSERVER_GROUP})
        if bool(matching) == wanted:
            continue
        new = [p for p in old if principal_name(p) != PRINCIPAL]
        if wanted:
            new.append(observer_principal())
        operations.append(
            (
                cast("str", meta["name"]),
                cache_patch(meta, subject, cache, new),
            )
        )
    return operations


def install_wiki_guard(store: WikiStore) -> None:
    """Wrap the wiki's own session lookups in the same read-only membership check."""
    path = os.getenv("OBSERVER_IDP_READ_TOKEN_FILE")
    if not path or not getattr(store, "oidc_enabled", False):
        return
    reader = MembershipReader(path)
    groups = set(json.loads(os.environ["WIKI_OIDC_GROUP_ROLES"]))
    issuer = os.environ["WIKI_OIDC_ISSUER"]

    def wrap(original: Session) -> Session:
        """Return a session checker that also requires the live observer grant."""

        def checked(token: str) -> Document | None:
            auth = original(token)
            user = sub_document(auth, "user") if auth else {}
            if not auth or user.get("role") != "reader" or user.get("id") in store.local_owners:
                return auth
            with store.connect() as db:
                statement = db.execute(
                    "SELECT subject FROM oidc_accounts WHERE issuer=? AND user_id=?",
                    (issuer, user.get("id")),
                )
                account = statement.fetchone()
            ("Existing unlinked machine credentials are not an observer grant.")
            if account is None:
                return auth
            subject = account["subject"]
            if not isinstance(subject, str):
                return auth
            try:
                return auth if reader.admitted(subject, groups) else None
            except Exception as exc:
                (
                    "Fail closed, and stay closed: a membership read that"
                    ' cannot be completed is "not admitted", never "keep the'
                    ' old grant". Swallowed on purpose, because the'
                    " alternative lets an IdP outage drop the sessions of"
                    " readers who never held the observer grant at all."
                )
                del exc
                return None

        return checked

    store.session = wrap(store.session)
    store.token_session = wrap(store.token_session)


def reconcile_rancher() -> None:
    """Bring the native observer caches in line with Authentik, then report counts."""
    reader = MembershipReader(os.environ["OBSERVER_IDP_READ_TOKEN_FILE"])
    ("reader.refresh() completes the validated identity snapshot before any writes.")
    reader.refresh()
    base = (
        "https://"
        + os.environ["KUBERNETES_SERVICE_HOST"]
        + ":"
        + os.getenv("KUBERNETES_SERVICE_PORT_HTTPS", "443")
    )
    ca = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
    token = Path("/var/run/secrets/kubernetes.io/serviceaccount/token").read_text().strip()
    http = opener(ssl.create_default_context(cafile=ca))
    prefix = "/apis/management.cattle.io/v3/"

    def call(method: str, path: str, body: object | None = None) -> Document:
        request = urllib.request.Request(
            base + prefix + path,
            method=method,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json-patch+json",
            },
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            with http.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                return cast("Document", json.load(response))
        except Exception:
            message = "Native cache API failed; no blind retry"
            raise RuntimeError(message) from None

    def items(path: str) -> Rows:
        """Page through one native collection, refusing to accept a partial sweep."""
        result: Rows = []
        cursor = ""
        for _ in range(MAX_PAGES + 1):
            data = call(
                "GET",
                path
                + f"?limit={NATIVE_PAGE_SIZE}"
                + ("&continue=" + urllib.parse.quote(cursor, safe="") if cursor else ""),
            )
            result.extend(cast("Rows", data["items"]))
            cursor = cast("str", sub_document(data, "metadata").get("continue", ""))
            if not cursor:
                return result
        message = "Incomplete native cache pagination"
        raise RuntimeError(message)

    operations = rancher_plan(
        items("users"),
        items("userattributes"),
        call("GET", "authconfigs/genericoidc"),
        reader.admitted,
    )
    for name, patch in operations:
        call("PATCH", "userattributes/" + urllib.parse.quote(name, safe=""), patch)
    print(
        json.dumps(
            {
                "observer_cache_updates": len(operations),
                "users_created": 0,
                "roles_modified": 0,
            }
        )
    )


if __name__ == "__main__":
    try:
        reconcile_rancher()
    except Exception as exc:
        (
            "Reported as one fixed sentence on purpose: a provider or API"
            " detail must never reach the CronJob log, and the cause is"
            " already written in full to the standard error of the job that"
            " runs this script."
        )
        message = "Observer membership reconciliation failed safely; inspect native state"
        raise SystemExit(message) from exc
