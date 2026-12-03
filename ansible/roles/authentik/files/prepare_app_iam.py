#!/usr/bin/env python3
"""Bounded empty-group IAM preparation. Default plan/check use GET only.

Not a foundation reconciler, lifecycle controller, or native integration rollout.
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
# Every create the tool may issue in one run: the marked groups plus a small,
# reviewed number of bindings. Anything larger is a plan bug, not a workload.
MAX_OPERATIONS = 9
# Authentik caps a list page at 100 rows; the sweep bounds how many pages we accept.
PAGE_SIZE = 100
PINNED = {
    "alchemmist": "9e33877a-3eaa-4541-98eb-8cdc10088ef6",
    "antropophag": "6015c85b-82e9-49ce-a4e3-0270c676e26d",
}
# Detailed OAuth/proxy and MFA serializers supplement polymorphic inventories.
# No device secrets, recovery codes, tokens, sessions or native service APIs read.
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


# Authentik answers every inventory endpoint with a JSON object; the tool only
# ever reads a reviewed subset of the fields, so one shape describes all of them.
if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    # One record as it arrives from the API or a private JSON file, before any key
    # has been proven present, unique and of the right type. One shape covers every
    # reviewed endpoint: the guards below narrow field by field as they read it.
    Record = dict[str, object]
    # Identity values Authentik uses as dictionary keys: pk is an int, every other
    # key (name, username, uuid, slug) is a string.
    Identity = str | int
    # Rows before unique() has proven their key present, unique and correctly typed.
    Rows = list[Record]
    # Group and role names as they appear in the catalog, reviewed inventory and
    # plan. Also the key type of every unique() index built on name, username or
    # slug, since unique() proves those columns are strings (only "pk" is an int).
    Name = str
    # The plan under review: what will be created, and the hashes proving which
    # inventory it was derived from.
    Plan = dict[str, object]
    # A staged recovery-evidence document, validated field by field below.
    Evidence = dict[str, object]

    # The bound API client returned by api_for(): one boundary-checked request per
    # call. The payload is optional, so this is a Protocol rather than a fixed-arity
    # Callable[]: a plain GET is legal and must stay typeable.
    class Api(Protocol):
        """The HTTPS client bound to one authentik deployment's credentials.

        Spelled as a Protocol rather than ``Callable[...]`` because the payload is
        optional: a payload-free GET must stay typeable, and the strict config
        rejects the ``...`` that a defaulted ``Callable`` would need.
        """

        @overload
        def __call__(self, method: str, endpoint: str) -> Record: ...

        @overload
        def __call__(self, method: str, endpoint: str, payload: Record) -> Record: ...

    # The catalog service records read from deploy/authentik/services.json.
    Service = dict[str, object]
    # The reviewed owner/Tim identity records the plan is checked against.
    Reviewed = dict[str, object]
    # Every reviewed collection, keyed by its API path.
    Snapshot = dict[str, Rows]


def require(condition: object, message: str) -> None:
    """Document the require operation."""
    if not condition:
        raise RuntimeError(message)


def encoded(value: object) -> bytes:
    """Return canonical JSON bytes: key order and spacing never affect a digest."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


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
    """Return a boundary-checked API client for the private credentials under ``root``."""
    private(root, directory=True)
    path = root / "credentials.json"
    private(path)
    credentials = json.loads(path.read_text())
    # Retired bootstrap spelling remains compatible; conflicting aliases fail.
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
    opener = urllib.request.build_opener(NoRedirect())  # default verified HTTPS context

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
            # Close without reading/logging: unclosed HTTPError ResourceWarnings can
            # echo an untrusted server reason phrase during garbage collection.
            error.close()
            message = "API request failed; outcome may be uncertain"
            raise RuntimeError(message) from None
        except (urllib.error.URLError, OSError, ValueError):
            # Never include response bodies, URLs, credentials or server errors.
            message = "API request failed; outcome may be uncertain"
            raise RuntimeError(message) from None

    return api


def rows(api: Api, path: str) -> Rows:
    """Return every row of one paginated collection, refusing a truncated sweep."""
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
        # require() above proved both, and proved the cursor is an int when present.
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
            and (
                type(item[key]) in (str, int) if key == "pk" else type(item[key]) is str
            )
            and item[key] not in result,
            "Missing/ambiguous inventory identity",
        )
        # require() above proved this key exists, is a usable identity and is new.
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
    """Load optional private recovery evidence and verify it names this tool revision."""
    if path is None:
        return None
    private(path)
    evidence: dict[str, object] = json.loads(path.read_text())
    # The document is a reviewed fixed schema: this require() is what makes the
    # field reads below total, so they read through casts to that schema.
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
        and re.fullmatch(r"[0-9a-f]{40}", cast("str", evidence["reviewed_commit"]))
        is not None
        and all(
            re.fullmatch(r"[0-9a-f]{64}", cast("str", evidence[k])) is not None
            for k in ("reviewed_tool_sha256", "backup_sha256", "restore_test_sha256")
        )
        and all(
            cast("str", evidence[k]).strip()
            for k in ("recovery_owner", "change_window")
        )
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
    """Return the staged create plan and the read-only inventory used to derive it."""
    require(stage in ("groups-only", "groups+empty-bindings"), "Unknown stage")
    actual = {
        slug: set(cast("Iterable[str]", s.get("appRoles", [])))
        for slug, s in services.items()
        if s.get("appRoles")
    }
    require(
        actual == {k: set(v) for k, v in ALLOWLIST.items()}, "Catalog allowlist changed"
    )
    require(
        all(reviewed.get(n, {}).get("idpUserUuid") == u for n, u in PINNED.items()),
        "Reviewed owner/Tim UUID mismatch",
    )
    state = snapshot(api)
    groups: dict[Name, Record] = cast(
        "dict[Name, Record]", unique(state["core/groups/"], "name")
    )
    users: dict[Name, Record] = cast(
        "dict[Name, Record]", unique(state["core/users/"], "username")
    )
    unique(state["core/users/"], "uuid")
    apps: dict[Name, Record] = cast(
        "dict[Name, Record]", unique(state["core/applications/"], "slug")
    )
    providers = unique(state["providers/all/"], "pk")
    names: set[Name] = {
        f"app-{slug}-{role}" for slug, roles in ALLOWLIST.items() for role in roles
    }
    require(
        # groups is indexed by "name", which unique() proved is always a str.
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
    # Never invent future PK pairs. Stage B is planned only AFTER Stage A GET verification.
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
        # The require() above proved app exists; restate it for the reads below.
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
        require(
            {groups[n]["pk"] for n in legacy_names} <= seen, "Legacy binding missing"
        )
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
    """Hold the exclusive preparation lock without unlinking its inode."""
    private(root, directory=True)
    fd = os.open(
        root / ".app-iam-prepare.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        private(root / ".app-iam-prepare.lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            message = "Another preparation invocation holds the lock"
            raise RuntimeError(message) from None
        yield
    finally:
        os.close(fd)  # never unlink a lock inode another invocation may hold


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
    """Caller holds exclusive local lock. No resume, rollback or automatic adoption."""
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
            status.exists()
            and json.loads(status.read_text()).get("status") == "complete",
            "Unresolved prior journal; manual inventory/review required",
        )
    run = journals / str(uuid4())
    run.mkdir(mode=0o700)
    sync_directory(journals)
    record = {"sha256": plan["sha256"], "status": "in-progress"}
    atomic_json(run / "run.json", record)
    try:
        # Second complete fresh snapshot immediately before first write.
        require(hashes(snapshot(api)) == hashes(state), "Baseline drift before apply")
        operations = cast("list[Record]", plan["operations"])
        for index, operation in enumerate(operations, 1):
            entry: dict[str, object] = {"operation": operation, "status": "pending"}
            path = run / f"{index:02d}.json"
            atomic_json(path, entry)  # durable intent BEFORE sending POST
            created = api(
                cast("str", operation["method"]),
                cast("str", operation["path"]),
                cast("Record", operation["payload"]),
            )
            require(
                "pk" in created
                and all(
                    created.get(k) == v
                    for k, v in cast("Record", operation["payload"]).items()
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
                created["pk"]
                not in unique(state[cast("str", operation["path"])], "pk"),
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
    """Plan, check, or apply the requested preparation stage under the local lock."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "action", choices=("plan", "check", "apply"), default="plan", nargs="?"
    )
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
            print(
                f"PASS: {count} verified create requests; no assignments or native rollout"
            )
            return 0
        plan, _ = build_plan(api, services, reviewed, args.stage, evidence)
        # Only the request allowlist and hashes, never an API response.
        print(json.dumps(plan, indent=2))
        return int(args.action == "check" and bool(plan["operations"]))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, KeyError, ValueError, TypeError, AttributeError):
        # Sanitized fixed text also covers malformed/untrusted API/input values.
        message = (
            "Preparation stopped: private input/API/schema/drift/approval or journal "
            "failure; inspect locally, never replay configure.py"
        )
        raise SystemExit(message) from None
