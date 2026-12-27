#!/usr/bin/env python3
"""Catalog-driven app groups and bounded OIDC admission; never manages people.

Default plan is GET-only. Unknown/discovered apps get EMPTY, non-admitting groups.
Native authorization is an explicit service contract, never inferred from a pod.

Module type aliases: ``Row``/``ByName`` document that Authentik indexes these
collections by name while a provider is addressed by pk, and ``Operation``
holds reviewed bindings ordered by that same comparable primary key.
"""

import argparse
import copy
import email.message
import fcntl
import hashlib
import json
import os
import re
import socket
import tempfile
import typing
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Never, cast, override

from app_iam import GROUP_MARKER, rows, validate_group

Row = dict[str, object]
ByName = dict[object, Row]
Operation = dict[str, object]
WantedScope = dict[str, str]
PROFILE_SCOPE_MAPPINGS = 2
Reader = Callable[[str, str], Row]
Writer = Callable[[str, str, dict[str, object] | None], Row | None]
Receipt = Callable[[str, object], None]

BASE = "https://auth.socrat.alchemmist.xyz/api/v3/"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
COLLECTIONS = (
    "core/groups/",
    "core/applications/",
    "providers/oauth2/",
    "propertymappings/provider/scope/",
    "policies/bindings/",
)


def require(ok: object, message: str) -> None:
    """Document the require operation."""
    if not ok:
        raise RuntimeError(message)


def mapping_view(value: object, message: str) -> Row:
    """Return a reviewed document section, refusing anything but a mapping."""
    if not isinstance(value, dict):
        raise TypeError(message)
    return typing.cast("Row", value)


def text_view(value: object, message: str) -> str:
    """Return a reviewed document field, refusing anything but text."""
    if not isinstance(value, str):
        raise TypeError(message)
    return value


def declared_groups(service: Mapping[str, object]) -> list[str]:
    """Return the group names a service declares, as the catalog spelled them."""
    return cast("list[str]", service.get("groups", []))


def scope_present(known: ByName, scope: WantedScope) -> bool:
    """Report whether a planned scope already exists in Authentik."""
    return mapping_name(scope) in known


def mapping_name(scope: WantedScope) -> str:
    """Return the name a planned scope will be created under."""
    return text_view(scope["name"], "Invalid scope name")


def created(response: Row | None) -> Row:
    """Return the document the API created or patched."""
    if response is None:
        msg = "Missing API response object"
        raise RuntimeError(msg)
    return response


def digest(value: object) -> str:
    """Document the digest operation."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def unique(items: list[Row], key: str) -> ByName:
    """Index reviewed rows by one identity, refusing a duplicated key."""
    found: ByName = {}
    for item in items:
        require(item[key] not in found, "Ambiguous " + key)
        found[item[key]] = item
    return found


def group_expression(aliases: Mapping[str, Sequence[str]]) -> str:
    """Document the group expression operation."""
    require(isinstance(aliases, dict), "Invalid claim aliases")
    for name, values in aliases.items():
        require(
            SLUG.fullmatch(name)
            and isinstance(values, list)
            and all(isinstance(v, str) and SLUG.fullmatch(v) for v in values),
            "Invalid group alias",
        )
        require(
            not any(
                v in ("homelab-owner", "authentik-admins", "homelab-platform-operator")
                or v.startswith("netbird-")
                for v in values
            ),
            "Privileged claim alias refused",
        )
    return (
        "names = [group.name for group in request.user.ak_groups.all()]\n"
        "aliases = " + repr(aliases) + "\n"
        "names = sorted(set(names + [alias for name in names for alias in "
        "aliases.get(name, [])]))\n"
    )


def profile_expression(base_expression: str, aliases: Mapping[str, Sequence[str]]) -> str:
    """Rewrite only the reviewed profile "groups" entry of the base mapping.

    Only transform the reviewed upstream profile groups entry: every other
    identity/avatar behavior is preserved verbatim and the global/default scope
    mapping is never mutated.
    """
    old = '"groups": [group.name for group in request.user.groups.all()],'
    require(base_expression.count(old) == 1, "Unreviewed base profile mapping")
    return group_expression(aliases) + base_expression.replace(old, '"groups": names,')


def contracts(
    services: Mapping[str, Mapping[str, object]], applications: ByName
) -> dict[str, dict[str, object]]:
    """Document the contracts operation."""
    result = {}
    for slug in sorted({*services, *map(str, applications)}):
        require(SLUG.fullmatch(slug), "Unsafe application slug")
        service = mapping_view(services.get(slug) or {}, "Invalid service catalog entry")
        roles = service.get("appRoles") or {
            "user": {"assignable": False, "nativeRole": "unreviewed"}
        }
        require(isinstance(roles, dict) and roles, "Missing roles")
        access = mapping_view(service.get("accessManagement") or {}, "Invalid access management")
        ready = access.get("state") == "ready"
        role_rows = mapping_view(roles, "Missing roles")
        for role_name, raw_settings in role_rows.items():
            role = text_view(role_name, "Invalid role name")
            settings = mapping_view(raw_settings, "Invalid role contract")
            require(
                bool(SLUG.fullmatch(role)) and type(settings.get("assignable")) is bool,
                "Invalid role contract",
            )
            result["app-" + slug + "-" + role] = {
                "slug": slug,
                "role": role,
                "enabled": ready and typing.cast("bool", settings["assignable"]),
                "reason": access.get("reason", "No reviewed native adapter"),
            }
    return result


def inventory(api: Reader) -> dict[str, list[Row]]:
    """Document the inventory operation."""
    return {
        p: sorted(
            rows(api, p + ("?superuser_full_list=true" if p == "core/applications/" else "")),
            key=lambda v: str(v["pk"]),
        )
        for p in COLLECTIONS
    }


def _existing_admission_pks(
    bindings: list[dict[str, object]], admissible: set[object], slug: str
) -> set[object]:
    """Verify each existing application binding and return the wired group PK set.

    Existing exact human bindings are preserved: never broadened, adopted,
    deleted or created by this generic reconciler.
    """
    seen = set()
    for b in bindings:
        require(
            b.get("enabled") is True
            and b.get("negate") is False
            and b.get("failure_result") is False
            and b.get("policy") is None
            and not b.get("expires"),
            "Complex/disabled/expiring policy needs review: " + slug,
        )
        if b.get("group"):
            require(b["group"] in admissible, "Unexpected admission group: " + slug)
            require(b["group"] not in seen, "Duplicate admission group")
            seen.add(b["group"])
        else:
            require(b.get("user") is not None, "Empty admission binding")
    return seen


def _plan_scope_migration(
    aliases: Mapping[str, Sequence[str]],
    mappings: ByName,
    provider: Row,
    slug: str,
    operations: list[Operation],
) -> None:
    """Plan the reviewed per-app profile/groups scope migration for one service.

    Preserves ONLY the reviewed default scopes (plus already-migrated homelab-app
    ones) on first migration; every other mapping stays wired to the provider.
    """
    known = mappings
    default = known.get("authentik default OAuth Mapping: OpenID 'profile'")
    require(
        default is not None and default["scope_name"] == "profile",
        "Default profile missing",
    )
    safe_default = cast("dict[str, object]", default)
    prefix = "homelab-app-" + slug + "-"

    wanted: list[WantedScope] = [
        {
            "name": prefix + "profile",
            "scope_name": "profile",
            "expression": profile_expression(
                text_view(safe_default["expression"], "Invalid profile scope"), aliases
            ),
        },
        {
            "name": prefix + "groups",
            "scope_name": "groups",
            "expression": group_expression(aliases) + 'return {"groups": names}',
        },
    ]
    for want in wanted:
        have = known.get(text_view(want["name"], "Invalid scope name"))
        if have:
            require(have.get("scope_name") == want["scope_name"], "Scope ownership mismatch")
            require(
                text_view(have.get("expression", ""), "Invalid existing scope").rstrip("\n")
                == text_view(want["expression"], "Invalid planned scope").rstrip("\n"),
                "Managed scope drift; explicit migration required",
            )
        else:
            operations.append({"kind": "mapping", "settings": want})
    pks = cast("list[object]", provider["property_mappings"])
    by_pk = {m["pk"]: m for m in known.values()}
    require(all(pk in by_pk for pk in pks), "Unknown provider scope")
    retained = [pk for pk in pks if by_pk[pk]["scope_name"] not in ("profile", "groups")]
    for pk in pks:
        m = by_pk[pk]
        if m["scope_name"] in ("profile", "groups"):
            require(
                m["name"]
                in (
                    safe_default["name"],
                    "homelab-groups",
                    prefix + "profile",
                    prefix + "groups",
                ),
                "Unreviewed custom profile/groups mapping",
            )
    wanted_pks = [
        known[mapping_name(scope)]["pk"] for scope in wanted if scope_present(known, scope)
    ]
    if len(wanted_pks) != PROFILE_SCOPE_MAPPINGS or set(pks) != set(retained + wanted_pks):
        operations.append(
            {
                "kind": "provider",
                "slug": slug,
                "retained": retained,
                "mappingNames": [w["name"] for w in wanted],
            }
        )


def build_plan(
    state: Mapping[str, list[Row]], services: Mapping[str, Mapping[str, object]]
) -> dict[str, object]:
    """Build the ordered access plan over the fresh inventory.

    Validates ALL contracts before any write, including existing ANY-mode
    bindings, and orders native scope claims BEFORE the group bindings that
    would open admission: operations sort group → mapping → provider → binding.
    """
    groups = unique(state["core/groups/"], "name")
    apps = unique(state["core/applications/"], "slug")
    providers = unique(state["providers/oauth2/"], "pk")
    mappings = unique(state["propertymappings/provider/scope/"], "name")
    declared = contracts(services, apps)
    operations: list[Operation] = []
    for name in declared:
        if name in groups:
            validate_group(groups[name])
            require(groups[name].get("children") == [], "App group has inherited children")
        else:
            operations.append({"kind": "group", "name": name})
    for slug, service in services.items():
        active = [n for n, c in declared.items() if c["slug"] == slug and c["enabled"]]
        if not active:
            continue
        recorded = apps.get(slug)
        require(
            recorded is not None
            and recorded.get("provider") in providers
            and recorded.get("policy_engine_mode") == "any",
            "Ready app/provider missing or mode drift: " + slug,
        )
        app = typing.cast("Row", recorded)
        provider = providers[app["provider"]]
        require(provider["name"] == "homelab-" + slug, "Provider ownership mismatch: " + slug)
        expected_group_names = set(declared_groups(service)) | set(active)
        bindings = [b for b in state["policies/bindings/"] if b["target"] == app["pk"]]
        admissible = {groups[n]["pk"] for n in expected_group_names if n in groups}
        seen = _existing_admission_pks(bindings, admissible, slug)
        operations.extend(
            {"kind": "binding", "slug": slug, "group": name}
            for name in active
            if name not in groups or groups[name]["pk"] not in seen
        )
        access = mapping_view(service.get("accessManagement") or {}, "Invalid access management")
        aliases = access.get("claimAliases")
        if aliases:
            _plan_scope_migration(
                typing.cast("Mapping[str, Sequence[str]]", aliases),
                mappings,
                provider,
                slug,
                operations,
            )
    order = {"group": 0, "mapping": 1, "provider": 2, "binding": 3}
    operations.sort(key=lambda op: order[text_view(op["kind"], "Unknown operation kind")])
    payload = {"services": services, "state": state, "operations": operations}
    return {"sha256": digest(payload), "operations": operations, "groups": declared}


def execute(
    api: Writer,
    state: dict[str, list[Row]],
    services: Mapping[str, Mapping[str, object]],
    expected: str,
    receipt: Receipt,
) -> int:
    """Apply the confirmed plan against a re-read inventory, with receipts.

    Refuses to start on any inventory/approval drift; when creating an extra
    admission binding it compares live bindings against the in-memory state that
    already accounts for the bindings created for this app during this run.
    Afterward it re-inventory and proves idempotence, and that existing group
    membership, apps and every original binding are unchanged (protected).
    """
    reader = typing.cast("Reader", api)
    fresh = inventory(reader)
    plan = build_plan(fresh, services)
    require(plan["sha256"] == expected and fresh == state, "Inventory/approval drift; no retry")
    receipt("preimage.json", {"state": state, "services": services, "plan": plan})
    current = copy.deepcopy(state)
    events: list[dict[str, object]] = []
    for op in typing.cast("list[Operation]", plan["operations"]):
        receipt("intent.json", op)
        groups = unique(current["core/groups/"], "name")
        apps = unique(current["core/applications/"], "slug")
        mappings = unique(current["propertymappings/provider/scope/"], "name")
        if op["kind"] == "group":
            require(
                not any(g["name"] == op["name"] for g in rows(api, "core/groups/")),
                "Group create race",
            )
            made = created(
                api(
                    "POST",
                    "core/groups/",
                    {
                        "name": op["name"],
                        "is_superuser": False,
                        "parents": [],
                        "children": [],
                        "users": [],
                        "roles": [],
                        "attributes": GROUP_MARKER,
                    },
                )
            )
            validate_group(made)
            require(made.get("users") == [] and made.get("children") == [], "Unsafe created group")
            current["core/groups/"].append(made)
        elif op["kind"] == "mapping":
            settings = mapping_view(op["settings"], "Missing scope settings")
            scope_name = text_view(settings["name"], "Invalid scope name")
            existing = rows(reader, "propertymappings/provider/scope/")
            require(
                not any(m["name"] == scope_name for m in existing),
                "Scope create race",
            )
            made = created(api("POST", "propertymappings/provider/scope/", settings))
            require(
                all(
                    text_view(made.get(k, ""), "Invalid scope response").rstrip("\n")
                    == text_view(value, "Invalid scope setting").rstrip("\n")
                    for k, value in settings.items()
                ),
                "Scope verification failed",
            )
            current["propertymappings/provider/scope/"].append(made)
        elif op["kind"] == "provider":
            providers = unique(current["providers/oauth2/"], "pk")
            pk = apps[op["slug"]]["provider"]
            provider_path = f"providers/oauth2/{pk}/"
            before = providers[pk]
            require(api("GET", provider_path, None) == before, "Provider CAS drift")
            ids = typing.cast("list[object]", op["retained"])
            names = typing.cast("list[str]", op["mappingNames"])
            ids += [mappings[name]["pk"] for name in names]
            response = api("PATCH", provider_path, {"property_mappings": ids})
            receipt("provider-response.json", response)
            made = created(api("GET", provider_path, None))
            observed = typing.cast("list[object]", made["property_mappings"])
            require(set(observed) == set(ids), "Provider verification failed")
            require(
                {k: v for k, v in made.items() if k != "property_mappings"}
                == {k: v for k, v in before.items() if k != "property_mappings"},
                "Non-scope provider drift",
            )
            current["providers/oauth2/"] = [
                made if p["pk"] == pk else p for p in current["providers/oauth2/"]
            ]
        else:
            target = text_view(apps[op["slug"]]["pk"], "Unknown application")
            group = groups[op["group"]]["pk"]
            now = rows(reader, "policies/bindings/?target=" + target)
            expected_bindings = [b for b in current["policies/bindings/"] if b["target"] == target]
            require(
                sorted(now, key=lambda b: str(b["pk"]))
                == sorted(expected_bindings, key=lambda b: str(b["pk"])),
                "Binding CAS drift",
            )
            made = created(
                api(
                    "POST",
                    "policies/bindings/",
                    {
                        "target": target,
                        "group": group,
                        "order": 100,
                        "enabled": True,
                        "negate": False,
                        "failure_result": False,
                    },
                )
            )
            require(
                made.get("group") == group
                and made.get("user") is None
                and made.get("policy") is None,
                "Binding verification failed",
            )
            current["policies/bindings/"].append(made)
        events.append({"operation": op, "object": made})
        receipt("events.json", events)
    after = inventory(reader)
    require(build_plan(after, services)["operations"] == [], "Reconciliation not idempotent")
    for path in ("core/groups/", "core/applications/", "policies/bindings/"):
        after_by = unique(after[path], "pk")

        def owned_fields(value: Row | None, path: str = path) -> object:
            """Drop the embedded read-only provider_obj before comparing apps.

            ApplicationSerializer embeds a read-only provider_obj which changes
            when we update that provider's scopes; it is not an app write.
            """
            if path == "core/applications/" and value is not None:
                return {k: v for k, v in value.items() if k != "provider_obj"}
            return cast("object", value)

        require(
            all(owned_fields(after_by.get(old["pk"])) == owned_fields(old) for old in state[path]),
            "Protected object drift: " + path,
        )
    receipt(
        "verified.json", {"operations": len(events), "idempotent": True, "plan_sha256": expected}
    )
    return len(events)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        _req: urllib.request.Request,
        fp: typing.IO[bytes] | None,
        _code: int,
        _msg: str,
        _headers: email.message.Message,
        _newurl: str,
    ) -> Never:
        """Refuse redirects by closing the body and raising instead."""
        if fp:
            fp.close()
        message = "API redirect refused"
        raise RuntimeError(message)


def api_for(root: Path) -> Writer:
    """Document the api for operation."""
    credential = root / "credentials.json"
    for path in (root, credential):
        require(
            not path.is_symlink()
            and path.stat().st_uid == os.getuid()
            and not path.stat().st_mode & 0o077,
            "Private owned credential path required",
        )
    token = json.loads(credential.read_text())["AUTHENTIK_BOOTSTRAP_TOKEN"]
    http = urllib.request.build_opener(NoRedirect())

    def api(method: str, path: str, data: dict[str, object] | None = None) -> Row | None:
        base, _query, _fragment = path.partition("?")
        allowed = method == "GET" and (
            base in COLLECTIONS or bool(re.fullmatch(r"providers/oauth2/\d+/", base))
        )
        allowed |= method == "POST" and base in (
            "core/groups/",
            "policies/bindings/",
            "propertymappings/provider/scope/",
        )
        allowed |= (
            method == "PATCH"
            and bool(re.fullmatch(r"providers/oauth2/\d+/", base))
            and set(data or {}) == {"property_mappings"}
        )
        require(allowed, "Request outside app-access boundary")
        req = urllib.request.Request(
            BASE + path,
            method=method,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            data=json.dumps(data).encode() if data is not None else None,
        )
        try:
            with http.open(req, timeout=40) as response:
                raw = response.read()
                document: dict[str, object] | None = json.loads(raw) if raw else None
                return document
        except urllib.error.HTTPError as e:
            status = e.code
            e.close()
            raise RuntimeError(
                "API HTTP " + str(status) + "; stop and inspect receipt, no retry"
            ) from None
        except (OSError, ValueError, urllib.error.URLError):
            message = "API outcome uncertain; stop and inspect receipt, no retry"
            raise RuntimeError(message) from None

    return api


def main() -> None:
    """Print the access plan and apply it only when its digest matches the confirmation."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm-sha256")
    p.add_argument("--public-edge", default="109.173.40.247")
    args = p.parse_args()
    original = socket.getaddrinfo
    socket.getaddrinfo = lambda h, *a, **kw: original(
        args.public_edge if h == "auth.socrat.alchemmist.xyz" else h, *a, **kw
    )
    api = api_for(args.root)
    lock_path = args.root / "app-access.lock"
    with lock_path.open("a") as lock:
        lock_path.chmod(0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        services = json.loads((args.root / "services.json").read_text())
        state = inventory(cast("Reader", api))
        plan = build_plan(state, services)
        print(
            json.dumps(
                {
                    "sha256": plan["sha256"],
                    "operations": plan["operations"],
                    "groups": plan["groups"],
                },
                indent=2,
            )
        )
        if not args.apply:
            return
        require(args.confirm_sha256 == plan["sha256"], "Explicit fresh plan hash required")
        os.umask(0o077)
        directory = Path(tempfile.mkdtemp(prefix="app-access-", dir=args.root))
        directory.chmod(0o700)

        def receipt(name: str, value: object) -> None:
            path = directory / name
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(value, indent=2))
            tmp.chmod(0o600)
            tmp.replace(path)
            require(json.loads(path.read_text()) == value, "Receipt verification failed")

        print("PRIVATE_RECEIPT", directory, flush=True)
        count = execute(
            api,
            state,
            services,
            text_view(plan["sha256"], "Invalid plan digest"),
            receipt,
        )
        print(
            "VERIFIED operations="
            + str(count)
            + "; people/legacy grants unchanged; repeat plan empty"
        )


if __name__ == "__main__":
    main()
