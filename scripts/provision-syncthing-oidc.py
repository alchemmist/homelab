#!/usr/bin/env python3
"""Register only Syncthing' native Authentik OIDC client for official oauth2-proxy.

Default GET-only plan. No users, memberships, flows, outposts or other apps change.
Apply requires the exact plan hash and a fresh encrypted identity backup receipt.
Credentials stay in private operator files and the Syncthing-namespace proxy Secret.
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
from typing import Protocol, cast

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("iam", ROOT / "scripts/spi-queue-oidc.py")
if spec is None or spec.loader is None:
    reason = "IAM client module could not be loaded"
    raise RuntimeError(reason)
iam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iam)
HOST = "sync.socrat.alchemmist.xyz"
CLIENT = "socrat-syncthing"
COOKIE_SECRET_BYTES = 32
BACKUP_MAX_AGE_SECONDS = 3600
APP: dict[str, object] = {
    "name": "Syncthing",
    "slug": "syncthing",
    "group": "Socrat",
    "meta_launch_url": "https://" + HOST + "/",
    "policy_engine_mode": "any",
    "meta_description": "Administration of the existing Syncthing device.",
}
PROVIDER = {
    "name": "homelab-syncthing",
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


class IamClient(Protocol):
    """The read/list/write surface of the shared iam API client."""

    def rows(self, path: str) -> "list[dict[str, object]]":
        """Collect all rows for an API path."""
        ...

    def call(self, method: str, path: str, value: object = None) -> object:
        """Call the pinned native API once."""
        ...


def as_list(payload: object) -> "list[object]":
    """Narrow a JSON array before ordering or membership comparison."""
    if not isinstance(payload, list):
        reason = "Expected a JSON array in the reviewed provider payload"
        raise TypeError(reason)
    return payload


def encode_cookie_secret(raw: bytes) -> str:
    """Encode the OAuth2-proxy cookie key with Go RawURLEncoding.

    oauth2-proxy SecretBytes uses Go RawURLEncoding, not
    standard base64.
    """
    iam.require("Cookie key must contain exactly32 bytes", ok=len(raw) == COOKIE_SECRET_BYTES)
    return base64.urlsafe_b64encode(raw).decode()


def write_private(path: Path, data: object) -> None:
    """Create an exclusively owned private JSON file and flush it to disk."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())


def inspect(
    api: IamClient,
) -> tuple[
    "dict[str, object]",
    "dict[str, object]",
    "dict[str, object] | None",
    "dict[str, object] | None",
]:
    """Collect the owner group, provider settings and live identity state."""
    owner_entry = iam.one(api, "core/groups/", "name", "syncthing-web-admins")
    iam.require("Existing owner group missing", ok=owner_entry is not None)
    owner = cast("dict[str, object]", owner_entry)
    iam.require(
        "Unexpected Syncthing admin group",
        ok=owner.get("attributes") == {"homelab_public_web_role": "syncthing"}
        and owner.get("is_superuser") is False
        and not any(owner.get(k) for k in ("parents", "children", "roles")),
    )
    flows: dict[str, dict[str, object]] = {}
    for key, value in iam.FLOWS.items():
        entry = iam.one(api, "flows/instances/", "slug", value)
        iam.require(
            "Existing authentication/consent/invalidation flow missing", ok=entry is not None
        )
        flows[key] = cast("dict[str, object]", entry)
    signing_entry = iam.one(
        api, "crypto/certificatekeypairs/", "name", "authentik Self-signed Certificate"
    )
    iam.require("Existing signing key missing", ok=signing_entry is not None)
    signing = cast("dict[str, object]", signing_entry)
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
    settings: dict[str, object] = {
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
    api: IamClient,
    owner: "dict[str, object]",
    settings: "dict[str, object]",
    provider: "dict[str, object] | None",
    app: "dict[str, object] | None",
    journal: "dict[str, object] | None",
) -> None:
    """Compare the live identity against the reviewed plan or refuse."""
    refusal = "Partial identity or missing private journal; no adoption/reset"
    if provider is None or app is None or journal is None:
        iam.require(refusal, ok=False)
        return
    iam.require(refusal, ok=journal.get("status") == "active")
    for key, value in settings.items():
        actual: object = provider.get(key)
        expected_value: object = value
        if key in ["property_mappings", "grant_types"]:
            actual = sorted(as_list(actual), key=str)
            expected_value = sorted(as_list(value), key=str)
        elif key == "redirect_uris":
            actual = iam.canonical_redirects(as_list(actual))
            expected_value = iam.canonical_redirects(as_list(value))
        iam.require("OIDC provider drift: " + key, ok=actual == expected_value)
    iam.require(
        "Identity ownership drift",
        ok=provider["pk"] == journal["provider_pk"] and str(app["pk"]) == str(journal["app_pk"]),
    )
    drift = "Client-secret drift; no rotation"
    provider_secret = provider.get("client_secret", "")
    journal_secret = journal.get("client_secret", "")
    iam.require(drift, ok=isinstance(provider_secret, str) and isinstance(journal_secret, str))
    iam.require(
        drift,
        ok=secrets.compare_digest(cast("str", provider_secret), cast("str", journal_secret)),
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
    """Plan and apply the Syncthing-only OIDC client registration.

    The private journal already exists with mode 0600 and is
    written without following symlinks. Credential delivery
    is operator-only; never mount this Secret in Syncthing.
    """
    p = argparse.ArgumentParser(description=__doc__)
    private = Path.home() / ".config/homelab/syncthing"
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
        journal = json.loads(file.read_text())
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
                    "allowed_group": "syncthing-web-admins",
                    "existing_identities_modified": False,
                }
            )
        )
        return
    iam.require("Exact fresh plan approval required", ok=a.approve_plan_hash == digest)
    if not provider:
        iam.private(a.backup_receipt)
        receipt = json.loads(a.backup_receipt.read_text())
        age = (datetime.now(UTC) - datetime.fromisoformat(receipt["observedAt"])).total_seconds()
        backup = Path(receipt["encryptedBackup"])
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
            "cookie_secret": encode_cookie_secret(secrets.token_bytes(COOKIE_SECRET_BYTES)),
        }
        write_private(file, journal)
        api = iam.API(a.credentials, write=True)
        created_provider = api.call(
            "POST",
            "providers/oauth2/",
            {**settings, "client_secret": journal["client_secret"]},
        )
        iam.require("Provider creation response malformed", ok=isinstance(created_provider, dict))
        provider_record = cast("dict[str, object]", created_provider)
        created_app = api.call(
            "POST", "core/applications/", {**APP, "provider": provider_record["pk"]}
        )
        iam.require("Application creation response malformed", ok=isinstance(created_app, dict))
        app_record = cast("dict[str, object]", created_app)
        api.call(
            "POST",
            "policies/bindings/",
            {
                "target": app_record["pk"],
                "group": owner["pk"],
                "order": 0,
                "enabled": True,
                "negate": False,
                "failure_result": False,
            },
        )
        journal.update(status="active", provider_pk=provider_record["pk"], app_pk=app_record["pk"])
        fd = os.open(file, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
        with os.fdopen(fd, "w") as f:
            json.dump(journal, f)
            f.flush()
            os.fsync(f.fileno())
        owner, settings, provider, app = inspect(api)
        validate(api, owner, settings, provider, app, journal)
        marker.unlink()
    old = subprocess.check_output(
        [
            "kubectl",
            "-n",
            "syncthing",
            "get",
            "secret",
            "syncthing-browser-oidc",
            "--ignore-not-found",
            "-o",
            "json",
        ]
    )
    existing: object = json.loads(old) if old.strip() else None
    if isinstance(existing, dict):
        metadata = existing.get("metadata")
        labels = metadata.get("labels", {}) if isinstance(metadata, dict) else {}
        iam.require(
            "Unexpected existing Secret owner",
            ok=isinstance(labels, dict) and labels.get("homelab-app") == "syncthing",
        )
    if not isinstance(journal, dict):
        iam.require(ok=False, message="Private client journal required before Secret delivery")
        return
    string_data: dict[str, str] = {
        "client-id": CLIENT,
        "client-secret": str(journal["client_secret"]),
        "cookie-secret": str(journal["cookie_secret"]),
    }
    payload: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "syncthing-browser-oidc",
            "namespace": "syncthing",
            "labels": {"homelab-app": "syncthing"},
        },
        "type": "Opaque",
        "stringData": string_data,
    }
    if isinstance(existing, dict):
        live_data = existing.get("data")
        iam.require("Existing Secret must carry data", ok=isinstance(live_data, dict))
        for name, value in string_data.items():
            encoded = cast("dict[str, object]", live_data).get(name, "")
            iam.require(
                "Runtime Secret drift; no silent rotation",
                ok=isinstance(encoded, str)
                and secrets.compare_digest(base64.b64decode(encoded), value.encode()),
            )
    else:
        subprocess.run(
            ["kubectl", "create", "-f", "-"],
            input=json.dumps(payload).encode(),
            stdout=subprocess.DEVNULL,
            check=True,
        )
    print(
        "Syncthing OIDC ready: existing owner group only; proxy Secret delivered; values withheld"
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
