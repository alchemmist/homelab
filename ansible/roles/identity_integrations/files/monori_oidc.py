"""Provision only Monori; never change existing human identities or MFA flows."""

import json
import os
import secrets
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import urlencode

from app_iam import rows, standard_scope_ids, validate_bindings

CLIENT_SECRET_MIN_LENGTH = 32


class Api(Protocol):
    """Reviewed minimal HTTP surface of the Authentik API."""

    def __call__(self, method: str, path: str, data: object = ...) -> object:
        """Perform one reviewed API call."""
        ...


def _g(value: object) -> dict[str, object]:
    """Narrow one decoded JSON document to a mapping."""
    return cast("dict[str, object]", value)


def _service(root: Path) -> "dict[str, object]":
    """Load the reviewed Monori service descriptor."""
    doc = json.loads((root / "monori-services.json").read_text())
    service = _g(doc["monori"])
    if service["groups"] != ["homelab-owner"]:
        msg = "Review Monori admission policy before expanding access"
        raise RuntimeError(msg)
    return service


def _find(
    api: Api, path: str, field: str, value: object, *, required: bool = True
) -> dict[str, object] | None:
    """Find one identity row; raise on malformed, ambiguous or (optionally) missing."""
    query: dict[str, object] = {field: value}
    if path == "core/applications/":
        query["superuser_full_list"] = "true"
    records = rows(api, path + "?" + urlencode(query))
    if any(field not in r or "pk" not in r for r in records):
        msg = "Malformed identity lookup: " + path
        raise RuntimeError(msg)
    found = [r for r in records if r[field] == value]
    if len(found) > 1 or (required and not found):
        msg = "Missing or ambiguous identity configuration: " + str(value)
        raise RuntimeError(msg)
    return found[0] if found else None


def _lookup(api: Api, path: str, field: str, value: object) -> dict[str, object]:
    """Require exactly one reviewed identity row."""
    row = _find(api, path, field, value)
    if row is None:
        msg = "Missing or ambiguous identity configuration: " + str(value)
        raise RuntimeError(msg)
    return row


def _member_and_owner(root: Path, api: Api) -> "tuple[dict[str, object], str]":
    """Admit Monori only for the one reviewed owner identity."""
    mapping_doc = json.loads((root / "monori-account-mappings.json").read_text())
    mapping = _g(cast("object", mapping_doc["antropophag"]))
    member = _lookup(api, "core/users/", "username", "antropophag")
    if member.get("uuid") != mapping["idpUserUuid"] or member.get("is_active") is not True:
        msg = "Review Monori member identity"
        raise RuntimeError(msg)
    owner = cast("str", _lookup(api, "core/groups/", "name", "homelab-owner")["pk"])
    return member, owner


def _retained_secret(
    root: Path, app: "dict[str, object] | None", provider: "dict[str, object] | None"
) -> str:
    """Keep one private retained client secret; refuse adopting existing apps."""
    path = root / "monori-client-secret"
    if path.is_symlink() or (
        path.exists() and (path.stat().st_mode & 0o077 or path.stat().st_uid != os.geteuid())
    ):
        msg = "Unsafe retained client secret"
        raise RuntimeError(msg)
    if not path.exists():
        if app or provider:
            msg = "Restore retained credentials; refusing to adopt an existing application"
            raise RuntimeError(msg)
        with open(path, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
            out.write(secrets.token_urlsafe(48))
    secret = path.read_text().strip()
    if len(secret) < CLIENT_SECRET_MIN_LENGTH:
        msg = "Invalid retained secret; refusing rotation"
        raise RuntimeError(msg)
    return secret


def _provider_config(api: Api, service: dict[str, object]) -> dict[str, object]:
    """Build the reviewed OAuth2 provider configuration."""
    return {
        "name": "homelab-monori",
        "client_type": "confidential",
        "client_id": "socrat-monori",
        "authentication_flow": _lookup(
            api, "flows/instances/", "slug", "default-authentication-flow"
        )["pk"],
        "authorization_flow": _lookup(
            api,
            "flows/instances/",
            "slug",
            "default-provider-authorization-explicit-consent",
        )["pk"],
        "invalidation_flow": _lookup(
            api, "flows/instances/", "slug", "default-provider-invalidation-flow"
        )["pk"],
        "signing_key": _lookup(
            api, "crypto/certificatekeypairs/", "name", "authentik Self-signed Certificate"
        )["pk"],
        "property_mappings": standard_scope_ids(rows(api, "propertymappings/provider/scope/")),
        "redirect_uris": [
            {
                "matching_mode": "strict",
                "url": service["redirect"],
                "redirect_uri_type": "authorization",
            }
        ],
        "sub_mode": "hashed_user_id",
        "issuer_mode": "per_provider",
        "include_claims_in_id_token": True,
        "grant_types": ["authorization_code"],
    }


def _verify_existing(provider: dict[str, object], config: dict[str, object], secret: str) -> None:
    """Refuse reconciliation unless the existing provider matches the review exactly."""
    retained = provider.get("client_secret")
    if not isinstance(retained, str) or not secrets.compare_digest(
        retained.encode(), secret.encode()
    ):
        msg = "Cannot verify retained Monori secret against provider; refusing reconciliation"
        raise RuntimeError(msg)
    for key, desired in config.items():
        current: object = provider.get(key)
        wanted: object = desired
        if key == "property_mappings":
            current = sorted(cast("list[str]", current or []))
            wanted = sorted(cast("list[str]", wanted))
        if current != wanted:
            msg = "Review existing Monori provider drift: " + key
            raise RuntimeError(msg)


def _ensure_bindings(
    api: Api, app: dict[str, object], member: dict[str, object], owner: str
) -> None:
    """Create only the two reviewed bindings; refuse any drift elsewhere."""
    bindings = rows(api, "policies/bindings/?" + urlencode({"target": app["pk"]}))
    users = [b for b in bindings if b.get("user") is not None]
    if users and (
        len(users) != 1
        or users[0]["user"] != member["pk"]
        or users[0].get("group")
        or users[0].get("policy")
        or not users[0].get("enabled")
        or users[0].get("negate")
        or users[0].get("failure_result")
    ):
        msg = "Monori user binding drift"
        raise RuntimeError(msg)
    if not validate_bindings([b for b in bindings if b.get("user") is None], {owner}):
        api(
            "POST",
            "policies/bindings/",
            {
                "target": app["pk"],
                "group": owner,
                "order": 0,
                "enabled": True,
                "failure_result": False,
            },
        )
    if not users:
        api(
            "POST",
            "policies/bindings/",
            {
                "target": app["pk"],
                "user": member["pk"],
                "order": 1,
                "enabled": True,
                "failure_result": False,
            },
        )


def configure_monori(root: Path, api: Api) -> str:
    """Create a confidential provider and attach it only after owner admission exists."""
    service = _service(root)
    member, owner = _member_and_owner(root, api)
    app = _find(api, "core/applications/", "slug", "monori", required=False)
    provider = _find(api, "providers/oauth2/", "name", "homelab-monori", required=False)
    by_client = _find(api, "providers/oauth2/", "client_id", "socrat-monori", required=False)
    if (by_client or {}).get("pk") != (provider or {}).get("pk"):
        msg = "Monori client ID collision"
        raise RuntimeError(msg)
    secret = _retained_secret(root, app, provider)
    config = _provider_config(api, service)
    if provider:
        _verify_existing(provider, config, secret)
    if app and (
        app.get("policy_engine_mode") != "any"
        or app.get("provider") not in (None, (provider or {}).get("pk"))
    ):
        msg = "Review existing Monori application drift"
        raise RuntimeError(msg)
    if not app:
        app = cast(
            "dict[str, object]",
            api(
                "POST",
                "core/applications/",
                {
                    "name": service["name"],
                    "slug": "monori",
                    "group": "Socrat",
                    "policy_engine_mode": "any",
                    "meta_launch_url": service["url"],
                    "meta_icon": service["icon"],
                },
            ),
        )
    _ensure_bindings(api, app, member, owner)
    if not provider:
        provider = cast(
            "dict[str, object]",
            api("POST", "providers/oauth2/", {**config, "client_secret": secret}),
        )
    if app.get("provider") is None:
        api("PATCH", "core/applications/monori/", {"provider": provider["pk"]})
    return secret
