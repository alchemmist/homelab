"""Pure retention guard; only the reviewed bootstrap may open group admission."""

from typing import cast

PRINCIPAL = "genericoidc_group://homelab-observer"


def retain_observer(
    original: dict[str, object],
    allowed: list[str],
    roles: list[dict[str, object]],
    ttl: dict[str, object],
) -> list[str]:
    """Retain the observer principal only while the reviewed defaults hold."""
    result = list(allowed)
    if PRINCIPAL not in cast("list[str]", original.get("allowedPrincipalIds", [])):
        return result
    safe = next(
        (
            r
            for r in roles
            if cast("dict[str, object]", r["metadata"])["name"] == "homelab-observer-login"
        ),
        None,
    )
    ready = bool(
        safe
        and safe.get("newUserDefault") is True
        and cast(
            "dict[str, object]",
            cast("dict[str, object]", safe["metadata"]).get("labels", {}),
        )["homelab.alchemmist.xyz/identity-profile"]
        == "observer-v1"
        and all(
            not r.get("newUserDefault")
            or cast("dict[str, object]", r["metadata"])["name"] == "homelab-observer-login"
            for r in roles
        )
        and (ttl.get("value") or ttl.get("default")) == "60"
    )
    if not ready:
        message = "Observer defaults drifted; do not silently rewrite active group admission"
        raise RuntimeError(message)
    if PRINCIPAL not in result:
        result.append(PRINCIPAL)
    return result


def authconfig_patch(
    original: dict[str, object], settings: dict[str, object]
) -> list[dict[str, object]]:
    """Do not overwrite another writer's admission/configuration changes."""
    return [
        {
            "op": "test",
            "path": "/metadata/uid",
            "value": cast("dict[str, object]", original["metadata"])["uid"],
        },
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": cast("dict[str, object]", original["metadata"])["resourceVersion"],
        },
    ] + [
        {"op": "add", "path": "/" + key.replace("~", "~0").replace("/", "~1"), "value": value}
        for key, value in settings.items()
    ]
