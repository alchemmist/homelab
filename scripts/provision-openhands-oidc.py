#!/usr/bin/env python3
"""Register only OpenHands' native Authentik OIDC client for official oauth2-proxy.

Default GET-only plan. No users, memberships, flows, outposts or other apps change.
Apply requires the exact plan hash and a fresh encrypted identity backup receipt.
Credentials stay in private operator files and the identity-namespace proxy Secret.
"""

import argparse
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import secrets
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:

    class Api(Protocol):
        """Authentik HTTP surface used by the plan."""

        def rows(self, path: str) -> "list[dict[str, object]]":
            """Return one page of parsed Authentik objects."""
            ...


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("iam", ROOT / "scripts/spi-queue-oidc.py")
if spec is None or spec.loader is None:
    msg = "cannot locate the iam helper module"
    raise RuntimeError(msg)
iam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iam)
HOST = "openhands.socrat.alchemmist.xyz"
CLIENT = "socrat-openhands"
APP = {
    "name": "OpenHands",
    "slug": "openhands",
    "group": "Socrat",
    "meta_launch_url": "https://" + HOST + "/canvas/",
    "policy_engine_mode": "any",
    "meta_description": (
        "Owner-only single-tenant Agent Canvas. Grants shell and shared workspace access."
    ),
}
PROVIDER = {
    "name": "homelab-openhands",
    "client_id": CLIENT,
    "client_type": "confidential",
    "sub_mode": "user_uuid",
    "grant_types": ["authorization_code", "refresh_token"],
    "include_claims_in_id_token": True,
    "access_token_validity": "minutes=5",
    "refresh_token_validity": "hours=8",
    "issuer_mode": "per_provider",
    "redirect_uris": [{"matching_mode": "strict", "url": "https://" + HOST + "/oauth2/callback"}],
}


COOKIE_SECRET_BYTES = 32
BACKUP_MAX_AGE_SECONDS = 3600


def encode_cookie_secret(raw: bytes) -> str:
    """Encode the cookie key the way oauth2-proxy SecretBytes expects.

    SecretBytes uses Go RawURLEncoding, not standard base64.
    """
    iam.require("Cookie key must contain exactly32 bytes", ok=len(raw) == COOKIE_SECRET_BYTES)
    return base64.urlsafe_b64encode(raw).decode()


def write_private(path: Path, data: "dict[str, object]") -> None:
    """Create one exclusive private JSON file with mode 0600."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())


def inspect(
    api: "Api",
) -> (
    "tuple["
    "dict[str, object], "
    "dict[str, object], "
    "dict[str, object] | None, "
    "dict[str, object] | None"
    "]"
):
    """Collect the existing owner group, provider plan and live identity."""
    owner = iam.one(api, "core/groups/", "name", "homelab-owner")
    iam.require("Existing owner group missing", ok=owner is not None)
    flows = {
        key: iam.one(api, "flows/instances/", "slug", value) for key, value in iam.FLOWS.items()
    }
    iam.require(
        "Existing authentication/consent/invalidation flow missing",
        ok=all(flows.values()),
    )
    signing = iam.one(
        api, "crypto/certificatekeypairs/", "name", "authentik Self-signed Certificate"
    )
    iam.require("Existing signing key missing", ok=signing is not None)
    mappings = api.rows("propertymappings/provider/scope/")
    selected = []
    for scope in ["openid", "profile", "email", "offline_access"]:
        found = [
            v
            for v in mappings
            if v.get("managed") == "goauthentik.io/providers/oauth2/scope-" + scope
        ]
        iam.require("Missing/ambiguous standard scope: " + scope, ok=len(found) == 1)
        selected.append(found[0]["pk"])
    groups = [
        v for v in mappings if v.get("name") == "homelab-groups" and v.get("scope_name") == "groups"
    ]
    iam.require(
        "Groups mapping drift",
        ok=len(groups) == 1
        and groups[0].get("expression")
        == 'return {"groups": [group.name for group in request.user.ak_groups.all()]}',
    )
    settings = {
        **PROVIDER,
        "signing_key": signing["pk"],
        "property_mappings": [*selected, groups[0]["pk"]],
        **{key: value["pk"] for key, value in flows.items()},
    }
    provider = iam.one(api, "providers/oauth2/", "name", PROVIDER["name"])
    by_client = iam.one(api, "providers/oauth2/", "client_id", CLIENT)
    iam.require(
        "Client-id collision",
        ok=(provider or {}).get("pk") == (by_client or {}).get("pk"),
    )
    app = iam.one(api, "core/applications/", "slug", APP["slug"])
    return owner, settings, provider, app


def validate(
    api: "Api",
    owner: "dict[str, object]",
    settings: "dict[str, object]",
    provider: "dict[str, object] | None",
    app: "dict[str, object] | None",
    journal: "dict[str, object] | None",
) -> None:
    """Verify the live identity still matches the recorded plan and journal."""
    if provider is None or app is None or journal is None or journal.get("status") != "active":
        msg = "Partial identity or missing private journal; no adoption/reset"
        raise RuntimeError(msg)
    for key, required_raw in settings.items():
        actual: object = provider.get(key)
        expected: object = required_raw
        if key in ["property_mappings", "grant_types"]:
            actual, expected = (
                sorted(cast("list[str]", provider.get(key) or [])),
                sorted(cast("list[str]", required_raw)),
            )
        if key == "redirect_uris":
            actual, expected = (
                iam.canonical_redirects(actual),
                iam.canonical_redirects(expected),
            )
        iam.require("OIDC provider drift: " + key, ok=actual == expected)
    iam.require(
        "Identity ownership drift",
        ok=provider["pk"] == journal["provider_pk"] and str(app["pk"]) == str(journal["app_pk"]),
    )
    iam.require(
        "Client-secret drift; no rotation",
        ok=secrets.compare_digest(
            cast("str", provider.get("client_secret", "")),
            cast("str", journal["client_secret"]),
        ),
    )
    iam.require(
        "Application drift",
        ok=app.get("provider") == provider["pk"] and all(app.get(k) == v for k, v in APP.items()),
    )
    bindings = api.rows("policies/bindings/?target=" + str(app["pk"]))
    iam.require("Unexpected application bindings", ok=len(bindings) == 1)
    b = bindings[0]
    iam.require(
        "Owner-only admission binding drift",
        ok=b.get("group") == owner["pk"]
        and not b.get("user")
        and not b.get("policy")
        and b.get("enabled") is True
        and b.get("negate") is False
        and b.get("failure_result") is False,
    )


def main() -> None:
    """Apply or verify the owner-only OpenHands OIDC registration plan.

    The private journal already exists with mode 0600 and is
    written without following symlinks. Credential delivery is
    operator-only; never mount this Secret in Canvas.
    """
    p = argparse.ArgumentParser(description=__doc__)
    private = Path.home() / ".config/homelab/openhands"
    p.add_argument("--credentials", type=Path, default=private / "authentik-api-token.json")
    p.add_argument("--state-dir", type=Path, default=private / "oidc")
    p.add_argument("--backup-receipt", type=Path, default=private / "oidc-backup-receipt.json")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    a = p.parse_args()
    os.umask(0o077)
    a.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    iam.require(
        "Unsafe state directory",
        ok=not a.state_dir.is_symlink() and not a.state_dir.stat().st_mode & 0o077,
    )
    lock = os.open(a.state_dir / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    marker = a.state_dir / "uncertain.json"
    file = a.state_dir / "client.json"
    iam.require("Uncertain prior write; inspect manually, do not retry", ok=not marker.exists())
    journal: dict[str, object] | None = None
    if file.exists():
        iam.private(file)
        journal = cast("dict[str, object]", json.loads(file.read_text()))
    api = iam.API(a.credentials)
    owner, settings, provider, app = inspect(api)
    if provider or app:
        validate(api, owner, settings, provider, app, journal)
    else:
        iam.require("Private journal without live identity; stop", ok=journal is None)
    context = {
        "application": APP,
        "provider": settings,
        "owner_group": owner["pk"],
        "existing": bool(provider),
        "tool_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
    if not a.apply:
        print(
            json.dumps(
                {
                    "plan_hash": digest,
                    "creates": 0 if provider else 3,
                    "allowed_group": "homelab-owner",
                    "existing_identities_modified": False,
                }
            )
        )
        return
    iam.require("Exact fresh plan approval required", ok=a.approve_plan_hash == digest)
    if not provider:
        iam.private(a.backup_receipt)
        receipt = cast("dict[str, object]", json.loads(a.backup_receipt.read_text()))
        age = (
            datetime.now(UTC) - datetime.fromisoformat(cast("str", receipt["observedAt"]))
        ).total_seconds()
        backup = Path(cast("str", receipt["encryptedBackup"]))
        iam.private(backup)
        iam.require(
            "Fresh valid encrypted backup required",
            ok=0 <= age <= BACKUP_MAX_AGE_SECONDS
            and hashlib.sha256(backup.read_bytes()).hexdigest() == receipt["sha256"],
        )
        write_private(marker, {"plan_hash": digest})
        journal = {
            "status": "pending",
            "client_secret": secrets.token_urlsafe(48),
            "cookie_secret": encode_cookie_secret(secrets.token_bytes(32)),
        }
        write_private(file, journal)
        api = iam.API(a.credentials, write=True)
        provider = api.call(
            "POST",
            "providers/oauth2/",
            {**settings, "client_secret": journal["client_secret"]},
        )
        app = api.call("POST", "core/applications/", {**APP, "provider": provider["pk"]})
        api.call(
            "POST",
            "policies/bindings/",
            {
                "target": app["pk"],
                "group": owner["pk"],
                "order": 0,
                "enabled": True,
                "negate": False,
                "failure_result": False,
            },
        )
        journal.update(status="active", provider_pk=provider["pk"], app_pk=app["pk"])
        fd = os.open(file, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
        with os.fdopen(fd, "w") as f:
            json.dump(journal, f)
            f.flush()
            os.fsync(f.fileno())
        owner, settings, provider, app = inspect(api)
        validate(api, owner, settings, provider, app, journal)
        marker.unlink()
    if journal is None:
        msg = "Missing private client journal for Secret delivery"
        raise RuntimeError(msg)
    raw_secret = subprocess.check_output(
        [
            "kubectl",
            "-n",
            "identity",
            "get",
            "secret",
            "openhands-oidc",
            "--ignore-not-found",
            "-o",
            "json",
        ]
    )
    old: dict[str, object] | None = None
    if raw_secret.strip():
        old = cast("dict[str, object]", json.loads(raw_secret))
        metadata = cast("dict[str, object]", old["metadata"])
        iam.require(
            "Unexpected existing Secret owner",
            ok=cast("dict[str, object]", metadata.get("labels", {})).get("homelab-app")
            == "openhands",
        )
    payload: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "openhands-oidc",
            "namespace": "identity",
            "labels": {"homelab-app": "openhands"},
        },
        "type": "Opaque",
        "stringData": {
            "client-id": CLIENT,
            "client-secret": journal["client_secret"],
            "cookie-secret": journal["cookie_secret"],
        },
    }
    if old:
        recorded = cast("dict[str, str]", old.get("data", {}))
        string_data = cast("dict[str, str]", payload["stringData"])
        for name, value in string_data.items():
            iam.require(
                "Runtime Secret drift; no silent rotation",
                ok=secrets.compare_digest(base64.b64decode(recorded.get(name, "")), value.encode()),
            )
    else:
        subprocess.run(
            ["kubectl", "create", "-f", "-"],
            input=json.dumps(payload).encode(),
            stdout=subprocess.DEVNULL,
            check=True,
        )
    print(
        "OpenHands OIDC ready: existing owner group only; proxy Secret delivered; values withheld"
    )


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        raise SystemExit(
            "STOP: "
            + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
            + "; inspect private state/uncertain marker; values withheld"
        ) from None
