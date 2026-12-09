#!/usr/bin/env python3
"""Pure, fail-closed one-time native bootstrap planner. No credentials or writes.

Snapshot input is private. Output contains only minimal configuration operations;
no client secrets, passwords, OAuth tokens, per-user grants, or group polling.
The profile's ongoing authorization is performed by native OIDC/Rancher RBAC.
"""

import argparse
import hashlib
import json
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
READ = {"get", "list", "watch"}
OWNER = "observer-v1"
GUEST_ROLE_ID = 3
GROUP_TYPE_OIDC = 3
NATIVE_ADMISSION_APP_COUNT = 4
SESSION_TTL_MINUTES = 60


def require(value: object, message: str) -> None:
    """Raise ValueError when a planner precondition fails."""
    if not value:
        raise ValueError(message)


def exact(rows: list[object], key: str, value: str) -> dict[str, object]:
    """Return the sole row matching the requested field; reject missing or ambiguous matches."""
    result = [row for row in cast("list[dict[str, object]]", rows) if row.get(key) == value]
    require(len(result) == 1, "Missing/ambiguous reviewed object: " + value)
    require(isinstance(result[0], dict), "Reviewed object is not a mapping")
    return result[0]


def kpatch(obj: dict[str, object], path: str, changes: dict[str, object]) -> dict[str, object]:
    """Build a JSON Patch guarded by the observed UID and resource version."""
    meta = cast("dict[str, object]", obj["metadata"])
    patch = [
        {"op": "test", "path": "/metadata/uid", "value": meta["uid"]},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": meta["resourceVersion"],
        },
    ]
    for field, value in changes.items():
        patch.append({"op": "add", "path": "/" + field, "value": value})
    return {"system": "kubernetes", "method": "PATCH", "path": path, "body": patch}


def build(state: object, policy: object) -> list[dict[str, object]]:
    """Plan native configuration changes, rejecting malformed state or unreviewed policy."""
    require(
        isinstance(state, dict) and isinstance(policy, dict),
        "Observer state and policy must be objects",
    )
    try:
        return _build(cast("dict[str, object]", state), cast("dict[str, object]", policy))
    except (KeyError, TypeError, AttributeError, IndexError):
        msg = "Malformed observer state/policy: missing field or incorrect nested structure"
        raise ValueError(msg) from None


def native_admission_ops(
    ops: list[dict[str, object]],
    state: dict[str, object],
    policy: dict[str, object],
    group: dict[str, object],
) -> None:
    """Queue admission bindings for reviewed native apps; leave all other grants alone."""
    for slug in cast("list[object]", policy["nativeAdmission"]):
        app = exact(cast("list[object]", state["apps"]), "slug", str(slug))
        require(
            app.get("provider") is not None and app["policy_engine_mode"] == "any",
            "Unexpected native app",
        )
        bindings = [
            cast("dict[str, object]", b)
            for b in cast("list[object]", state["bindings"])
            if cast("dict[str, object]", b).get("target") == app["pk"]
        ]
        require(
            all(
                {"enabled", "negate", "policy", "user", "failure_result", "group"} <= set(b)
                and b.get("enabled") is True
                and b.get("negate") is False
                and not b.get("policy")
                and not b.get("user")
                and not b.get("failure_result")
                and b.get("group")
                for b in bindings
            ),
            "Complex app admission; do not broaden it implicitly",
        )
        own = [b for b in bindings if b.get("group") == group["pk"]]
        require(len(own) <= 1, "Duplicate observer admission")
        if not own:
            ops.append(
                {
                    "system": "authentik",
                    "method": "POST",
                    "path": "policies/bindings/",
                    "body": {
                        "target": app["pk"],
                        "group": group["pk"],
                        "enabled": True,
                        "negate": False,
                        "failure_result": False,
                        "order": 100,
                        "user": None,
                        "policy": None,
                    },
                }
            )


def harbor_project_ops(
    ops: list[dict[str, object]],
    harbor: dict[str, object],
    state: dict[str, object],
    policy: dict[str, object],
    native_groups: list[dict[str, object]],
) -> None:
    """Queue removals for existing Harbor memberships of the observer group."""
    for project in cast("list[object]", harbor["projects"]):
        require(
            project in cast("list[object]", cast("dict[str, object]", state["harbor"])["projects"]),
            "Missing project",
        )
        members = cast("dict[str, object]", cast("dict[str, object]", state["harbor"])["projects"])[
            str(project)
        ]
        existing = [
            member
            for member in cast("list[dict[str, object]]", members)
            if member.get("entity_type") == "g" and member.get("entity_name") == policy["group"]
        ]
        require(len(existing) <= 1, "Duplicate Harbor group membership")
        if existing:
            require(
                existing[0]["role_id"] == GUEST_ROLE_ID,
                "Existing group is not Guest; no silent downgrade/adoption",
            )
            require(
                len(native_groups) == 1 and existing[0].get("entity_id") == native_groups[0]["id"],
                "Harbor membership does not reference the reviewed OIDC group",
            )
            require(
                type(existing[0].get("id")) is int and cast("int", existing[0]["id"]) > 0,
                "Missing owned Harbor member identity",
            )
            ops.append(
                {
                    "system": "harbor",
                    "method": "DELETE",
                    "path": (
                        "/api/v2.0/projects/" + str(project) + "/members/" + str(existing[0]["id"])
                    ),
                    "body": None,
                }
            )


def require_native_definitions_match(
    login: dict[str, object],
    role: dict[str, object],
    binding: dict[str, object],
    definitions: object,
) -> None:
    """Require the deployed rancher RBAC objects to match the reviewed definitions."""
    for actual, desired in zip(
        [login, role, binding], cast("list[object]", definitions), strict=False
    ):
        desired_obj = cast("dict[str, object]", desired)
        for key, value in desired_obj.items():
            if key == "metadata":
                metadata_obj = cast("dict[str, object]", actual["metadata"])
                inner = cast("dict[str, object]", value)
                require(
                    all(
                        (
                            all(
                                cast("dict[str, object]", metadata_obj.get("labels", {})).get(
                                    label_key
                                )
                                == label_value
                                for label_key, label_value in cast(
                                    "dict[str, object]", inner_value
                                ).items()
                            )
                            if inner_key == "labels"
                            else metadata_obj.get(inner_key) == inner_value
                        )
                        for inner_key, inner_value in inner.items()
                    ),
                    "Native object ownership drift",
                )
            else:
                require(
                    actual.get(key) == value,
                    "Native object specification drift: " + key,
                )


def _build(state: dict[str, object], policy: dict[str, object]) -> list[dict[str, object]]:
    """Build the observer onboarding migration plan.

    Source RBAC must be activated/reviewed before enabling group
    admission. Default User grants cluster creation and User Base grants
    long-lived token minting, so neither is a safe fallback for a new
    strict UI observer. Harbor's default can allow every logged-in user
    to create projects; creation is restricted before enabling observer
    admission while existing project push/pull robot memberships and the
    owner OIDC admin group stay untouched. Only this group's Harbor
    admission is closed (the Guest CLI cache is not revocable), and
    admission is applied last while all existing groups/clients/native
    identities stay put.
    """
    require(
        all([policy["version"] == 1, policy["group"] == "homelab-observer"]),
        "Unreviewed profile",
    )
    require(
        all(
            [
                set(cast("list[object]", policy["nativeAdmission"]))
                == {"grafana", "wiki", "rancher", "argocd"},
                len(cast("list[object]", policy["nativeAdmission"])) == NATIVE_ADMISSION_APP_COUNT,
                cast("dict[str, object]", policy["harbor"])["enabled"] is False,
            ]
        ),
        "Unreviewed app scope",
    )
    require(
        cast("dict[str, object]", policy["harbor"])["projects"]
        == ["homelab", "library", "spi-triage"],
        "Unreviewed project scope",
    )
    rancher = cast("dict[str, object]", policy["rancher"])
    require(
        all(
            [
                rancher["groupPrincipal"] == "genericoidc_group://homelab-observer",
                rancher["cluster"] == "local",
                rancher["globalRole"] == "homelab-observer-login",
                rancher["clusterRole"] == "homelab-observer-cluster",
            ]
        ),
        "Unreviewed principal/cluster",
    )
    require(
        all(
            [
                rancher["humanSessionMinutes"] == SESSION_TTL_MINUTES,
                rancher["denyExtCredentialMinting"] is True,
                rancher["legacySelfCredentialsReadOnly"] is True,
            ]
        ),
        "Unreviewed session/token policy",
    )
    group = exact(cast("list[object]", state["groups"]), "name", str(policy["group"]))
    require(
        all(
            [
                group.get("is_superuser") is False,
                group.get("roles") == [],
                group.get("parents") == [],
            ]
        ),
        "Observer must not carry IdP administration or inherited grants",
    )
    supported_targets = {
        cast("dict[str, object]", app)["pk"]
        for app in cast("list[object]", state["apps"])
        if cast("dict[str, object]", app)["slug"] in cast("list[object]", policy["nativeAdmission"])
    }
    harbor_app = exact(cast("list[object]", state["apps"]), "slug", "harbor")
    gated_targets = {harbor_app["pk"]}
    unexpected = [
        binding_row
        for binding_row in (
            cast("dict[str, object]", b) for b in cast("list[object]", state["bindings"])
        )
        if binding_row.get("group") == group["pk"]
        and binding_row.get("enabled")
        and binding_row.get("target") not in supported_targets | gated_targets
    ]
    require(
        not unexpected,
        "Observer still admits unsupported apps; migrate legacy admission before rollout",
    )
    login = cast("dict[str, object]", state["rancherLoginRole"])
    require(
        all(
            [
                cast("dict[str, object]", login["metadata"])["name"] == rancher["globalRole"],
                cast(
                    "dict[str, object]",
                    cast("dict[str, object]", login["metadata"]).get("labels", {}),
                ).get("homelab.alchemmist.xyz/identity-profile")
                == OWNER,
            ]
        ),
        "Native login role has not been deployed under reviewed ownership",
    )
    require(login.get("newUserDefault") is True, "Safe new-user default role is not active")
    for raw_rule in cast("list[object]", login.get("rules", [])):
        rule = cast("dict[str, object]", raw_rule)
        require(
            not set(cast("list[object]", rule.get("resources", [])))
            & {"tokens", "kubeconfigs", "clusters", "*"},
            "Login role can mint credentials or create infrastructure",
        )
    role = cast("dict[str, object]", state["rancherClusterRole"])
    require(
        all(
            [
                cast("dict[str, object]", role["metadata"])["name"] == rancher["clusterRole"],
                cast(
                    "dict[str, object]",
                    cast("dict[str, object]", role["metadata"]).get("labels", {}),
                ).get("homelab.alchemmist.xyz/identity-profile")
                == OWNER,
            ]
        ),
        "Native cluster role ownership mismatch",
    )
    require(
        all(
            [
                role.get("context") == "cluster",
                not role.get("roleTemplateNames"),
                not role.get("administrative"),
                not role.get("external"),
            ]
        ),
        "Unexpected role inheritance",
    )
    for raw_rule in cast("list[object]", role["rules"]):
        rule = cast("dict[str, object]", raw_rule)
        require(
            all(
                [
                    set(cast("list[object]", rule.get("verbs", []))) <= READ,
                    "*" not in cast("list[object]", rule.get("resources", [])),
                    "*" not in cast("list[object]", rule.get("apiGroups", [])),
                ]
            ),
            "Cluster role is not a bounded reader",
        )
        require(
            not set(cast("list[object]", rule.get("resources", [])))
            & {
                "secrets",
                "configmaps",
                "pods/log",
                "pods/exec",
                "pods/attach",
                "pods/portforward",
                "nodes/proxy",
                "services/proxy",
                "serviceaccounts/token",
                "tokens",
                "kubeconfigs",
                "clusterroles",
                "clusterrolebindings",
                "roles",
                "rolebindings",
            },
            "Sensitive reader grant",
        )
    binding = cast("dict[str, object]", state["rancherGroupBinding"])
    require(
        all(
            [
                binding.get("groupPrincipalName") == rancher["groupPrincipal"],
                binding.get("roleTemplateName") == rancher["clusterRole"],
                binding.get("clusterName") == "local",
                cast("dict[str, object]", binding["metadata"]).get("namespace") == "local",
                not any(binding.get(x) for x in ["userName", "userPrincipalName", "groupName"]),
            ]
        ),
        "Group binding must not be per-user or point at another cluster",
    )
    definitions: object = json.loads(
        (ROOT / "deploy/platform/rancher/public-entry/files/observer-rbac.json").read_text()
    )
    require_native_definitions_match(login, role, binding, definitions)
    require(
        not any(
            login.get(k)
            for k in [
                "inheritedClusterRoles",
                "inheritedFleetWorkspacePermissions",
                "inheritedNamespacedRules",
                "namespacedRules",
            ]
        ),
        "Hidden login inheritance",
    )
    require(not role.get("externalRules"), "Unexpected external role rules")
    ops: list[dict[str, object]] = []
    for raw_default in cast("list[object]", state["globalRoles"]):
        default = cast("dict[str, object]", raw_default)
        if (
            default.get("newUserDefault")
            and cast("dict[str, object]", default["metadata"])["name"] != rancher["globalRole"]
        ):
            require(
                cast("dict[str, object]", default["metadata"])["name"] in {"user", "user-base"},
                "Unknown default grant; review",
            )
            ops.append(
                kpatch(
                    default,
                    "/apis/management.cattle.io/v3/globalroles/"
                    + str(cast("dict[str, object]", default["metadata"])["name"]),
                    {"newUserDefault": False},
                )
            )
    setting = cast("dict[str, object]", state["rancherSessionSetting"])
    require(
        cast("dict[str, object]", setting["metadata"])["name"] == "auth-user-session-ttl-minutes",
        "Unexpected setting",
    )
    if (setting.get("value") or setting.get("default")) != "60":
        ops.append(
            kpatch(
                setting,
                "/apis/management.cattle.io/v3/settings/auth-user-session-ttl-minutes",
                {"value": "60"},
            )
        )
    harbor = cast("dict[str, object]", policy["harbor"])
    require(
        harbor["groupType"] == GROUP_TYPE_OIDC
        and harbor["roleId"] == GUEST_ROLE_ID
        and harbor["projectCreationRestriction"] == "adminonly",
        "Not a reviewed Harbor Guest policy",
    )
    require(
        cast("dict[str, object]", state["harbor"])["oidcGroupsClaim"] == "groups"
        and cast("dict[str, object]", state["harbor"])["oidcAdminGroup"] == "homelab-owner",
        "Harbor OIDC mapping drift",
    )
    if cast("dict[str, object]", state["harbor"])["projectCreationRestriction"] != "adminonly":
        ops.append(
            {
                "system": "harbor",
                "method": "PUT",
                "path": "/api/v2.0/configurations",
                "body": {"project_creation_restriction": "adminonly"},
            }
        )
    native_groups = cast(
        "list[dict[str, object]]", cast("dict[str, object]", state["harbor"])["groups"]
    )
    require(
        len(native_groups) <= 1
        and all(
            g.get("group_name") == policy["group"] and g.get("group_type") == GROUP_TYPE_OIDC
            for g in native_groups
        ),
        "Ambiguous/non-OIDC Harbor group",
    )
    harbor_project_ops(ops, harbor, state, policy, native_groups)
    auth = cast("dict[str, object]", state["rancherAuth"])
    require(
        auth.get("enabled") is True
        and auth.get("accessMode") == "restricted"
        and auth.get("groupsClaim") == "groups",
        "Rancher authentication is not the reviewed restricted provider",
    )
    allowed = cast("list[object]", auth["allowedPrincipalIds"])
    require(
        len(set(allowed)) == len(allowed),
        "Ambiguous admission",
    )
    if rancher["groupPrincipal"] not in allowed:
        ops.append(
            kpatch(
                auth,
                "/apis/management.cattle.io/v3/authconfigs/genericoidc",
                {
                    "allowedPrincipalIds": [
                        *allowed,
                        rancher["groupPrincipal"],
                    ]
                },
            )
        )
    for gated in [
        binding_row
        for binding_row in (
            cast("dict[str, object]", b) for b in cast("list[object]", state["bindings"])
        )
        if binding_row.get("target") == harbor_app["pk"] and binding_row.get("group") == group["pk"]
    ]:
        require(
            gated.get("enabled") is True
            and gated.get("negate") is False
            and not gated.get("policy")
            and not gated.get("user")
            and not gated.get("failure_result"),
            "Complex gated Harbor admission; stop for review",
        )
        require(
            isinstance(gated.get("pk"), str) and gated["pk"],
            "Missing Harbor binding identity",
        )
        ops.append(
            {
                "system": "authentik",
                "method": "DELETE",
                "path": "policies/bindings/" + str(gated["pk"]) + "/",
                "body": None,
            }
        )
    native_admission_ops(ops, state, policy, group)
    return ops


def main() -> None:
    """Print proposed operations and their approval hash from a private snapshot."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument(
        "--policy", type=Path, default=ROOT / "deploy/identity/observer/profile.json"
    )
    args = parser.parse_args()
    require(
        not args.snapshot.is_symlink()
        and args.snapshot.is_file()
        and args.snapshot.stat().st_mode & 0o077 == 0,
        "Snapshot must be a private regular file",
    )
    state: object = json.loads(args.snapshot.read_text())
    policy: object = json.loads(args.policy.read_text())
    operations = build(state, policy)
    digest = hashlib.sha256(
        json.dumps(
            {"snapshot": state, "policy": policy, "operations": operations},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    print(json.dumps({"applied": False, "plan_hash": digest, "operations": operations}, indent=2))


if __name__ == "__main__":
    main()
