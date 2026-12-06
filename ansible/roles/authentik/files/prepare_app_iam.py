#!/usr/bin/env python3
"""Bounded empty-group IAM preparation. Default plan/check use GET only.

Not a foundation reconciler, lifecycle controller, or native integration rollout.

The private type aliases describe one reviewed JSON shape per role in this
file, all narrowed field by field by the guards as they are read:

* ``Record`` is one row as it arrives from the API or a private JSON file,
  before any key has been proven present, unique and of the right type; one
  shape covers every reviewed endpoint because Authentik answers each
  inventory endpoint with a JSON object and only reviewed fields are read.
* ``Identity`` is an identity value Authentik uses as a dictionary key: pk is
  an int, every other key (name, username, uuid, slug) is a string.
* ``Rows`` is a list of records before unique() has proven each key present,
  unique and correctly typed.
* ``Name`` covers group and role names as they appear in the catalog, the
  reviewed inventory and the plan, and every unique() index built on name,
  username or slug, since unique() proves those columns are strings (only
  "pk" is an int).
* ``Plan`` is the plan under review: what will be created plus the hashes
  proving which inventory it was derived from.
* ``Evidence`` is a staged recovery-evidence document, validated below.
* ``Service`` is a catalog service record from deploy/authentik/services.json,
  ``Reviewed`` a reviewed owner/Tim identity record, and ``Snapshot`` maps
  each reviewed collection path to its rows.
* ``Api`` is the bound client api_for() returns, whose payload-optional shape
  (a plain GET must stay typeable) is documented on the Protocol itself.

The top-level failure boundary converts every preparation failure, including
malformed or untrusted API or input values, into one sanitized fixed message.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import IO, TYPE_CHECKING, Never, Protocol, cast, overload, override
from uuid import uuid4

BASE = "https://auth.socrat.alchemmist.xyz/api/v3/"
MARKER = {"homelab_app_iam": 1}
ALLOWLIST = {
    "grafana": ("viewer", "editor"),
    "harbor": ("user",),
    "rancher": ("user",),
    "open-webui": ("user",),
    "n8n": ("user",),
    "wiki": ("reader", "editor"),
    "lms": ("student",),
}
MAX_OPERATIONS = 9
PAGE_SIZE = 100
PINNED = {
    "alchemmist": "9e33877a-3eaa-4541-98eb-8cdc10088ef6",
    "antropophag": "6015c85b-82e9-49ce-a4e3-0270c676e26d",
}
COLLECTIONS = (
    "core/groups/",
    "core/users/",
    "providers/all/",
    "providers/oauth2/",
    "providers/proxy/",
    "core/applications/",
    "policies/bindings/",
    "stages/all/",
    "stages/authenticator/validate/",
    "stages/authenticator/totp/",
    "flows/instances/",
    "flows/bindings/",
    "propertymappings/all/",
    "outposts/instances/",
)


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    Record = dict[str, object]
    Identity = str | int
    Rows = list[Record]
    Name = str
    Plan = dict[str, object]
    Evidence = dict[str, object]

    class Api(Protocol):
        """The HTTPS client bound to one authentik deployment's credentials.

        Returned by api_for() for one boundary-checked request per call. Spelled
        as a Protocol rather than ``Callable[...]`` because the payload is
        optional: a payload-free GET must stay typeable, and the strict config
        rejects the ``...`` that a defaulted ``Callable`` would need.
        """

        @overload
        def __call__(self, method: str, endpoint: str) -> Record: ...

        @overload
        def __call__(self, method: str, endpoint: str, payload: Record) -> Record: ...

    Service = dict[str, object]
    Reviewed = dict[str, object]
    Snapshot = dict[str, Rows]


def require(condition: object, message: str) -> None:
    """Document the require operation."""
    if not condition:
        raise RuntimeError(message)


def encoded(value: object) -> bytes:
    """Return canonical JSON bytes: key order and spacing never affect a digest."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: object) -> str:
    """Return the stable sha256 of ``value``'s canonical JSON form."""
    return hashlib.sha256(encoded(value)).hexdigest()


def tool_hash() -> str:
    """Return the sha256 of this file, which reviewed evidence must name."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def private(path: Path, *, directory: bool = False) -> None:
    """Stop unless ``path`` is a private, owned, non-symlink file or directory."""
    s = path.lstat()
    require(
        not stat.S_ISLNK(s.st_mode)
        and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode))
        and s.st_uid == os.getuid()
        and not s.st_mode & 0o077,
        "Private owned directory/file required",
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        _req: urllib.request.Request,
        fp: IO[bytes] | None,
        _code: int,
        _msg: str,
        _headers: object,
        _newurl: str,
    ) -> Never:
        """Refuse redirects by closing the body and raising instead."""
        if fp is not None:
            fp.close()
        message = "API redirect refused"
        raise RuntimeError(message)


def api_for(root: Path) -> Api:
    """Return a boundary-checked API client for the private credentials under ``root``.

    Requests are limited to COLLECTIONS, the reviewed inventory endpoints (the
    detailed OAuth/proxy and MFA serializers complement the polymorphic ones); no
    device secrets, recovery codes, tokens, sessions or native service APIs are
    read. The retired AUTHENTIK_BOOTSTRAP_TOKEN spelling stays compatible, and
    conflicting token aliases fail. Every network failure is converted into one
    sanitized fixed RuntimeError without response bodies, URLs, credentials or
    server errors (HTTPError responses are closed without reading/logging so an
    unclosed ResourceWarning cannot echo an untrusted server reason phrase during
    garbage collection), and HTTP redirects are refused; the HTTPS context is the
    default verified one.
    """
    private(root, directory=True)
    path = root / "credentials.json"
    private(path)
    credentials = json.loads(path.read_text())
    tokens = [
        credentials[k]
        for k in ("AUTHENTIK_API_TOKEN", "AUTHENTIK_BOOTSTRAP_TOKEN")
        if k in credentials
    ]
    require(
        tokens and all(isinstance(t, str) and t and t == tokens[0] for t in tokens),
        "Private API token unavailable or ambiguous",
    )
    token = tokens[0]
    opener = urllib.request.build_opener(NoRedirect())

    def api(method: str, endpoint: str, payload: Record | None = None) -> Record:
        require(
            method in ("GET", "POST")
            and endpoint.split("?", maxsplit=1)[0] in COLLECTIONS
            and (method == "GET" or endpoint in ("core/groups/", "policies/bindings/")),
            "Request outside preparation boundary",
        )
        request = urllib.request.Request(
            BASE + endpoint,
            method=method,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
            data=encoded(payload) if payload is not None else None,
        )
        try:
            with opener.open(request, timeout=45) as response:
                document: dict[str, object] = json.loads(response.read())
                return document
        except urllib.error.HTTPError as error:
            error.close()
            message = "API request failed; outcome may be uncertain"
            raise RuntimeError(message) from None
        except (urllib.error.URLError, OSError, ValueError):
            message = "API request failed; outcome may be uncertain"
            raise RuntimeError(message) from None

    return api


def rows(api: Api, path: str) -> Rows:
    """Return every row of one paginated collection, refusing a truncated sweep.

    Authentik caps a list page at PAGE_SIZE rows, so the sweep bounds how many
    pages it accepts and each page's ``results``/``pagination`` shape is proven
    before use: the cursor, when present, is an int pointing to 0 or the next page.
    """
    result: Rows = []
    for page in range(1, 1001):
        query: dict[str, str | int] = {"page_size": PAGE_SIZE, "page": page}
        if path == "core/applications/":
            query["superuser_full_list"] = "true"
        data = api("GET", path + "?" + urllib.parse.urlencode(query))
        results = data.get("results")
        pagination = data.get("pagination")
        require(
            type(results) is list
            and type(pagination) is dict
            and "next" in cast("dict[str, object]", pagination),
            "Incomplete paginated inventory",
        )
        result.extend(cast("Rows", results))
        nxt = cast("dict[str, object]", pagination)["next"]
        require(
            nxt is None or (type(nxt) is int and nxt in (0, page + 1)),
            "Unexpected pagination cursor",
        )
        if nxt is None or nxt == 0:
            return result
    message = "Pagination limit exceeded"
    raise RuntimeError(message)


def unique(items: Rows, key: str) -> dict[Identity, Record]:
    """Index ``items`` by ``key``, refusing any inventory with an ambiguous identity.

    The guard below proves the key column's type: "pk" is Authentik's integer
    primary key, every other reviewed column is a string. Callers that look a name
    up therefore cast the index they built, rather than re-deriving that here.
    """
    result: dict[Identity, Record] = {}
    for item in items:
        require(
            key in item
            and (type(item[key]) in (str, int) if key == "pk" else type(item[key]) is str)
            and item[key] not in result,
            "Missing/ambiguous inventory identity",
        )
        result[cast("Identity", item[key])] = item
    return result


def snapshot(api: Api) -> dict[str, Rows]:
    """Read every reviewed collection, so a plan is derived from one complete view."""
    state: dict[str, Rows] = {}
    for path in COLLECTIONS:
        items = rows(api, path)
        unique(items, "pk")
        state[path] = sorted(items, key=encoded)
    return state


def hashes(state: dict[str, Rows]) -> dict[str, str]:
    """Digest every collection so an unchanged inventory is provable, not assumed."""
    return {path: digest(items) for path, items in state.items()}


def empty_group(group: dict[str, object]) -> None:
    """Stop unless ``group`` is marked, empty and free of every relation."""
    require(
        group.get("is_superuser") is False
        and all(
            type(group.get(k)) is list and group[k] == []
            for k in ("parents", "children", "users", "roles")
        )
        and group.get("parent") is None
        and type(group.get("attributes")) is dict
        and group["attributes"] == MARKER
        and type(group["attributes"].get("homelab_app_iam")) is int,
        "App group is not explicitly marked, empty and relation-free",
    )


def group_payload(name: Name) -> Record:
    """Build a marked, empty app group with no roles or inherited access."""
    return {
        "name": name,
        "is_superuser": False,
        "parents": [],
        "children": [],
        "users": [],
        "roles": [],
        "attributes": dict(MARKER),
    }


def evidence_input(path: Path | None) -> Evidence | None:
    """Load optional private recovery evidence and verify it names this tool revision.

    The document is a reviewed fixed schema: the require() below is what makes
    the field reads in this function total, so they read through casts to that
    schema.
    """
    if path is None:
        return None
    private(path)
    evidence: dict[str, object] = json.loads(path.read_text())
    required = {
        "version",
        "reviewed_commit",
        "reviewed_tool_sha256",
        "backup_sha256",
        "restore_test_sha256",
        "recovery_owner",
        "change_window",
        "writers_paused",
    }
    require(
        set(evidence) == required
        and evidence["version"] == 1
        and evidence["writers_paused"] is True
        and re.fullmatch(r"[0-9a-f]{40}", cast("str", evidence["reviewed_commit"])) is not None
        and all(
            re.fullmatch(r"[0-9a-f]{64}", cast("str", evidence[k])) is not None
            for k in ("reviewed_tool_sha256", "backup_sha256", "restore_test_sha256")
        )
        and all(cast("str", evidence[k]).strip() for k in ("recovery_owner", "change_window"))
        and evidence["reviewed_tool_sha256"] == tool_hash(),
        "Reviewed backup/recovery evidence invalid",
    )
    return evidence


def _require_pinned(
    users: dict[Name, Record],
    groups: dict[Name, Record],
    reviewed: dict[Name, Reviewed],
) -> None:
    """Require every pinned identity to be present and unchanged with legacy groups."""
    for name, uuid in PINNED.items():
        entry = users.get(name)
        membership = cast("list[object]", entry["groups"]) if entry else []
        legacy = cast("list[str]", reviewed[name]["groups"])
        require(
            entry is not None
            and entry.get("uuid") == uuid
            and entry.get("is_active") is True
            and entry.get("type") == "internal",
            "Pinned active owner/Tim missing or changed",
        )
        require(
            all(g in groups and groups[g]["pk"] in membership for g in legacy),
            "Pinned legacy membership missing",
        )


def build_plan(
    api: Api,
    services: dict[str, Service],
    reviewed: dict[str, Reviewed],
    stage: str = "groups-only",
    evidence: Evidence | None = None,
) -> tuple[Plan, Snapshot]:
    """Return the staged create plan and the read-only inventory used to derive it.

    The unique() indexes on name/username/slug are cast to ``Name`` keys because
    unique() proved those columns are strings. Future PK pairs are never
    invented: the groups+empty-bindings stage is planned only after the
    groups-only stage's GET verification. When the stage includes bindings, the
    bound is MAX_OPERATIONS: the marked groups plus a small reviewed number of
    bindings; anything larger is a plan bug, not a workload.
    """
    require(stage in ("groups-only", "groups+empty-bindings"), "Unknown stage")
    actual = {
        slug: set(cast("Iterable[str]", s.get("appRoles", [])))
        for slug, s in services.items()
        if s.get("appRoles")
    }
    require(actual == {k: set(v) for k, v in ALLOWLIST.items()}, "Catalog allowlist changed")
    require(
        all(reviewed.get(n, {}).get("idpUserUuid") == u for n, u in PINNED.items()),
        "Reviewed owner/Tim UUID mismatch",
    )
    state = snapshot(api)
    groups: dict[Name, Record] = cast("dict[Name, Record]", unique(state["core/groups/"], "name"))
    users: dict[Name, Record] = cast("dict[Name, Record]", unique(state["core/users/"], "username"))
    unique(state["core/users/"], "uuid")
    apps: dict[Name, Record] = cast(
        "dict[Name, Record]", unique(state["core/applications/"], "slug")
    )
    providers = unique(state["providers/all/"], "pk")
    names: set[Name] = {f"app-{slug}-{role}" for slug, roles in ALLOWLIST.items() for role in roles}
    require(
        not any(
            name.startswith("app-") and name not in names
            for name in cast("Iterable[str]", groups.keys())
        ),
        "Unexpected app group; separate review required",
    )
    for name in names & groups.keys():
        empty_group(groups[name])
    app_pks = {g["pk"] for n, g in groups.items() if n in names}
    for user in users.values():
        require(
            type(user.get("groups")) is list
            and not app_pks.intersection(cast("list[object]", user["groups"])),
            "App membership present or user inventory incomplete",
        )
    _require_pinned(users, groups, reviewed)
    require(
        users["antropophag"].get("is_superuser") is False
        and groups["homelab-owner"]["pk"]
        not in cast("list[object]", users["antropophag"]["groups"]),
        "Tim privilege drift",
    )
    missing = names - groups.keys()
    require(
        stage == "groups-only" or not missing,
        "Run groups-only first; binding pairs require existing group PKs",
    )
    operations: list[Record] = [
        {"method": "POST", "path": "core/groups/", "payload": group_payload(name)}
        for name in sorted(missing)
    ]
    bindings = state["policies/bindings/"]
    for slug in sorted(ALLOWLIST):
        app = apps.get(slug)
        require(
            app is not None
            and app.get("policy_engine_mode") == "any"
            and app.get("provider") in providers,
            "Application/provider missing or not ANY",
        )
        application = cast("Record", app)
        legacy: object = services[slug].get("groups")
        require(
            type(legacy) is list
            and legacy
            and len(set(legacy)) == len(legacy)
            and all(n in groups and not n.startswith("app-") for n in legacy),
            "Missing/invalid legacy admission groups",
        )
        legacy_names = cast("list[Name]", legacy)
        allowed_names = legacy_names + [f"app-{slug}-{r}" for r in ALLOWLIST[slug]]
        allowed = {groups[n]["pk"] for n in allowed_names if n in groups}
        seen: set[object] = set()
        for binding in bindings:
            if binding.get("target") != application["pk"]:
                continue
            group = binding.get("group")
            require(
                group in allowed
                and group not in seen
                and binding.get("user", "missing") is None
                and binding.get("policy", "missing") is None
                and binding.get("enabled") is True
                and binding.get("negate") is False
                and binding.get("failure_result") is False,
                "Unexpected/duplicate/incomplete application binding",
            )
            seen.add(group)
        require({groups[n]["pk"] for n in legacy_names} <= seen, "Legacy binding missing")
        if stage == "groups+empty-bindings":
            operations.extend(
                {
                    "method": "POST",
                    "path": "policies/bindings/",
                    "payload": {
                        "target": application["pk"],
                        "group": groups[name]["pk"],
                        "enabled": True,
                        "negate": False,
                        "failure_result": False,
                        "user": None,
                        "policy": None,
                        "order": 100,
                    },
                }
                for name in sorted(set(allowed_names) - set(legacy_names))
                if groups[name]["pk"] not in seen
            )
    require(len(operations) <= MAX_OPERATIONS, "Preparation request bound exceeded")
    context = {
        "version": 1,
        "tool_sha256": tool_hash(),
        "services": services,
        "reviewed": reviewed,
        "stage": stage,
        "evidence": evidence,
        "snapshot_hashes": hashes(state),
        "operations": operations,
    }
    return {
        "sha256": digest(context),
        "tool_sha256": context["tool_sha256"],
        "stage": stage,
        "snapshot_hashes": context["snapshot_hashes"],
        "evidence_sha256": digest(evidence) if evidence is not None else None,
        "operations": operations,
    }, state


@contextmanager
def locked(root: Path) -> Iterator[None]:
    """Hold the exclusive preparation lock without unlinking its inode.

    The lock inode is never unlinked because another invocation may hold it.
    """
    private(root, directory=True)
    fd = os.open(root / ".app-iam-prepare.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        private(root / ".app-iam-prepare.lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            message = "Another preparation invocation holds the lock"
            raise RuntimeError(message) from None
        yield
    finally:
        os.close(fd)


def sync_directory(path: Path) -> None:
    """Flush directory entries to disk before continuing."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path: Path, value: object) -> None:
    """Replace a JSON file atomically and sync both its contents and directory entry."""
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    pending = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded(value))
            handle.flush()
            os.fsync(handle.fileno())
        pending.replace(path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if pending.exists():
            pending.unlink()


def apply_plan(
    api: Api,
    root: Path,
    services: dict[str, Service],
    reviewed: dict[str, Reviewed],
    stage: str,
    evidence: Evidence | None,
    approval: str | None,
) -> int:
    """Caller holds exclusive local lock. No resume, rollback or automatic adoption.

    A second complete fresh snapshot is taken immediately before the first
    write, and each operation is journaled and fsynced as durable intent
    before its POST is sent.
    """
    require(evidence is not None, "Apply requires reviewed backup/recovery evidence")
    plan, state = build_plan(api, services, reviewed, stage, evidence)
    require(
        approval == plan["sha256"],
        "Approval mismatch or baseline drift; review fresh plan",
    )
    journals = root / "app-iam-prepare-journal"
    if not journals.exists():
        journals.mkdir(mode=0o700)
        sync_directory(root)
    private(journals, directory=True)
    for previous in journals.iterdir():
        private(previous, directory=True)
        status = previous / "run.json"
        if status.exists():
            private(status)
        require(
            status.exists() and json.loads(status.read_text()).get("status") == "complete",
            "Unresolved prior journal; manual inventory/review required",
        )
    run = journals / str(uuid4())
    run.mkdir(mode=0o700)
    sync_directory(journals)
    record = {"sha256": plan["sha256"], "status": "in-progress"}
    atomic_json(run / "run.json", record)
    try:
        require(hashes(snapshot(api)) == hashes(state), "Baseline drift before apply")
        operations = cast("list[Record]", plan["operations"])
        for index, operation in enumerate(operations, 1):
            entry: dict[str, object] = {"operation": operation, "status": "pending"}
            path = run / f"{index:02d}.json"
            atomic_json(path, entry)
            created = api(
                cast("str", operation["method"]),
                cast("str", operation["path"]),
                cast("Record", operation["payload"]),
            )
            require(
                "pk" in created
                and all(
                    created.get(k) == v for k, v in cast("Record", operation["payload"]).items()
                ),
                "Create response mismatch; stop and inventory",
            )
            if operation["path"] == "core/groups/":
                empty_group(created)
            else:
                require(
                    created.get("user", "missing") is None
                    and created.get("policy", "missing") is None,
                    "Create binding response incomplete",
                )
            require(
                created["pk"] not in unique(state[cast("str", operation["path"])], "pk"),
                "Create returned pre-existing object; stop",
            )
            entry.update(status="created", pk=created["pk"])
            atomic_json(path, entry)
            affected = state[cast("str", operation["path"])]
            affected.append(created)
            affected.sort(key=encoded)
            fresh = snapshot(api)
            require(
                hashes(fresh) == hashes(state),
                "Unexpected post-create drift; stop and inventory",
            )
            state = fresh
            entry.update(status="verified", snapshot_hashes=hashes(state))
            atomic_json(path, entry)
        final, _ = build_plan(api, services, reviewed, stage, evidence)
        require(
            not final["operations"] and final["snapshot_hashes"] == hashes(state),
            "Post-apply verification failed",
        )
        record.update(status="complete", snapshot_hashes=hashes(state))
        atomic_json(run / "run.json", record)
    except BaseException:
        record["status"] = "stopped-uncertain"
        atomic_json(run / "run.json", record)
        raise
    return len(operations)


def main() -> int:
    """Plan, check, or apply the requested preparation stage under the local lock.

    The printed plan carries only the request allowlist and hashes, never an
    API response.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("action", choices=("plan", "check", "apply"), default="plan", nargs="?")
    parser.add_argument(
        "--stage",
        choices=("groups-only", "groups+empty-bindings"),
        default="groups-only",
    )
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--approve-sha256")
    args = parser.parse_args()
    with locked(args.root):
        api = api_for(args.root)
        services = json.loads((args.root / "services.json").read_text())
        reviewed = json.loads((args.root / "account-mappings.json").read_text())
        evidence = evidence_input(args.evidence)
        if args.action == "apply":
            count = apply_plan(
                api,
                args.root,
                services,
                reviewed,
                args.stage,
                evidence,
                args.approve_sha256,
            )
            print(f"PASS: {count} verified create requests; no assignments or native rollout")
            return 0
        plan, _ = build_plan(api, services, reviewed, args.stage, evidence)
        print(json.dumps(plan, indent=2))
        return int(args.action == "check" and bool(plan["operations"]))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, KeyError, ValueError, TypeError, AttributeError):
        message = (
            "Preparation stopped: private input/API/schema/drift/approval or journal "
            "failure; inspect locally, never replay configure.py"
        )
        raise SystemExit(message) from None
