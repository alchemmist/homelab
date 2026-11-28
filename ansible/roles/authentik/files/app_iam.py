"""Shared additive application admission contract; no human grants or role elevation."""

from collections.abc import Callable
from typing import cast
from urllib.parse import urlencode

PAGE_LIMIT = 1000
ApiCall = Callable[[str, str], dict[str, object]]


LEGACY_GROUPS = [
    "homelab-owner",
    "homelab-platform-operator",
    "homelab-project-maintainer",
    "homelab-observer",
    "homelab-machine-owner",
    "homelab-chat-user",
    "lms-students",
    "lms-teachers",
]


def app_groups(
    services: dict[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """App groups."""
    result: dict[str, dict[str, object]] = {}
    for slug, service in services.items():
        app_roles = cast("dict[str, dict[str, object]]", service.get("appRoles", {}))
        access = cast("dict[str, object]", service.get("accessManagement", {}))
        ready = access.get("state", "ready") == "ready"
        for role, settings in app_roles.items():
            result[f"app-{slug}-{role}"] = {
                **settings,
                "assignable": settings.get("assignable") is True and ready,
            }
    return result


def admission_groups(
    slug: str,
    service: dict[str, object],
) -> list[str]:
    """Admission groups."""
    # Legacy membership remains valid; this is admission, NOT native RBAC.
    groups = cast("list[str]", service.get("groups", ["homelab-owner"]))
    app_roles = cast("dict[str, dict[str, object]]", service.get("appRoles", {}))
    access = cast("dict[str, object]", service.get("accessManagement", {}))
    ready = access.get("state", "ready") == "ready"
    return groups + [
        f"app-{slug}-{role}"
        for role, settings in app_roles.items()
        if settings.get("assignable") is True and ready
    ]


def rows(
    api: ApiCall,
    path: str,
) -> list[dict[str, object]]:
    """Follow Authentik page numbers, never arbitrary next URLs with credentials."""
    result: list[dict[str, object]] = []
    page = 1
    while True:
        data = api(
            "GET",
            path
            + ("&" if "?" in path else "?")
            + urlencode({"page_size": 100, "page": page}),
        )
        results = cast("list[dict[str, object]]", data["results"])
        result.extend(results)
        pagination = cast("dict[str, object]", data.get("pagination", {}))
        if not pagination.get("next"):
            return result
        page += 1
        if page > PAGE_LIMIT:
            message = "Pagination limit exceeded"
            raise RuntimeError(message)


GROUP_MARKER = {"homelab_app_iam": 1}


def validate_group(group: dict[str, object]) -> None:
    """Validate group."""
    # Authentik 2026.8.6 uses plural parents (M2M), not legacy parent.
    # Missing/null/reduced responses are not evidence of absence of privilege.
    if (
        group.get("is_superuser") is not False
        or type(group.get("parents")) is not list
        or group["parents"] != []
        or type(group.get("roles")) is not list
        or group["roles"] != []
        or group.get("parent") is not None
    ):
        raise RuntimeError(
            "App group must be non-superuser without inheritance/RBAC: "
            + str(group["name"])
        )
    if group.get("attributes") != GROUP_MARKER:
        raise RuntimeError(
            "Refusing adoption of unmarked app group: " + str(group["name"])
        )


def validate_bindings(
    bindings: list[dict[str, object]],
    allowed: set[str],
) -> set[str]:
    """Do not silently reset UI policy, or accept bypasses in ANY mode."""
    seen: set[str] = set()
    for binding in bindings:
        group = cast("str", binding.get("group"))
        if (
            group not in allowed
            or group in seen
            or binding.get("user")
            or binding.get("policy")
            or not binding.get("enabled", True)
            or binding.get("negate", False)
            or binding.get("failure_result", False)
        ):
            message = (
                "Application binding drift; review UI policy before reconciliation"
            )
            raise RuntimeError(message)
        seen.add(group)
    return seen


def standard_scope_ids(
    scopes: list[dict[str, object]],
    required: tuple[str, ...] = ("openid", "profile", "email"),
) -> list[object]:
    """Select exact upstream defaults, never arbitrary same-scope app mappings."""
    result: list[object] = []
    for scope in required:
        name = "authentik default OAuth Mapping: OpenID '" + scope + "'"
        selected = [
            m for m in scopes if m.get("name") == name and m.get("scope_name") == scope
        ]
        if len(selected) != 1:
            raise RuntimeError("Missing/ambiguous default OIDC scope: " + scope)
        result.append(selected[0]["pk"])
    return result
