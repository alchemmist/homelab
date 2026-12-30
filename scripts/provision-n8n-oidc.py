#!/usr/bin/env python3
"""Register only n8n's native Authentik OIDC client for socrat-n8n SSO login.

Scoped twin of provision-openhands-oidc.py: same iam module, same rails.
Default GET-only plan. No users, memberships, flows, outposts or other apps change.
Apply requires the exact plan hash and a fresh encrypted identity backup receipt.
Native OIDC creates accounts and synchronizes instance roles at login.
Credential delivery stays in the operator-only
Secret automation/socrat-authentik-n8n; it is never printed.
"""

import argparse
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
HOST = "n8n.socrat.alchemmist.xyz"
CLIENT = "socrat-n8n"
BACKUP_MAX_AGE_SECONDS = 3600
ROLE_EXPRESSION = """if ak_is_group_member(request.user, name="homelab-owner"):
    return {}
role = "global:member"
if ak_is_group_member(request.user, name="app-n8n-admin"):
    role = "global:admin"
return {"n8n_instance_role": role}"""
NEW_DESCRIPTION = "Sign in with Authentik. Your n8n role is assigned at login."
APP: dict[str, object] = {
    "name": "n8n",
    "slug": "n8n",
    "group": "Socrat",
    "meta_launch_url": "https://" + HOST + "/",
    "policy_engine_mode": "any",
    "meta_description": NEW_DESCRIPTION,
}
PROVIDER = {
    "name": "homelab-n8n",
    "client_id": CLIENT,
    "client_type": "confidential",
    "sub_mode": "user_uuid",
    "grant_types": ["authorization_code"],
    "include_claims_in_id_token": True,
    "access_token_validity": "minutes=5",
    "refresh_token_validity": "hours=8",
    "issuer_mode": "per_provider",
    "redirect_uris": [
        {
            "matching_mode": "strict",
            "url": "https://" + HOST + "/rest/sso/oidc/callback",
        }
    ],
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
    owner_entry = iam.one(api, "core/groups/", "name", "homelab-owner")
    iam.require("Existing owner group missing", ok=owner_entry is not None)
    owner = cast("dict[str, object]", owner_entry)
    flows: dict[str, dict[str, object]] = {}
    for key, value in iam.FLOWS.items():
        entry = iam.one(api, "flows/instances/", "slug", value)
        iam.require(
            "Existing authentication/consent/invalidation flow missing",
            ok=entry is not None,
        )
        flows[key] = cast("dict[str, object]", entry)
    signing_entry = iam.one(
        api, "crypto/certificatekeypairs/", "name", "authentik Self-signed Certificate"
    )
    iam.require("Existing signing key missing", ok=signing_entry is not None)
    signing = cast("dict[str, object]", signing_entry)
    mappings = api.rows("propertymappings/provider/scope/")
    selected = []
    for scope in ["openid", "profile", "email"]:
        found = [
            v
            for v in mappings
            if v.get("managed") == "goauthentik.io/providers/oauth2/scope-" + scope
        ]
        iam.require(
            "Missing/ambiguous standard scope: " + scope,
            ok=len(found) == 1,
        )
        selected.append(found[0]["pk"])
    admin = iam.one(api, "core/groups/", "name", "app-n8n-admin")
    iam.require(
        "Missing or privileged admin group",
        ok=bool(admin and not admin["is_superuser"]),
    )
    roles = [v for v in mappings if v.get("scope_name") == "n8n"]
    iam.require(
        "Missing or unexpected n8n instance role mapping",
        ok=len(roles) == 1 and roles[0].get("expression") == ROLE_EXPRESSION,
    )
    selected.append(roles[0]["pk"])
    settings = {
        **PROVIDER,
        "signing_key": signing["pk"],
        "property_mappings": selected,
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
) -> bool:
    """Compare the live identity against the reviewed plan or refuse."""
    refusal = "Partial identity or missing private journal; no adoption/reset"
    if provider is None or app is None or journal is None:
        iam.require(refusal, ok=False)
        return False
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
        ok=provider["pk"] == journal["provider_pk"]
        and str(app["pk"]) == str(journal["app_pk"]),
    )
    drift = "Client-secret drift; no rotation"
    provider_secret = provider.get("client_secret", "")
    journal_secret = journal.get("client_secret", "")
    iam.require(
        drift, ok=isinstance(provider_secret, str) and isinstance(journal_secret, str)
    )
    iam.require(
        drift,
        ok=secrets.compare_digest(
            cast("str", provider_secret), cast("str", journal_secret)
        ),
    )
    iam.require(
        "Application drift",
        ok=app.get("provider") == provider["pk"]
        and all(app.get(k) == v for k, v in APP.items()),
    )
    bindings = api.rows("policies/bindings/?target=" + str(app["pk"]))
    group = iam.one(api, "core/groups/", "name", "app-n8n-user")
    iam.require("Existing n8n group missing", ok=group is not None)
    expected = {owner["pk"], group["pk"]}
    actual = {b.get("group") for b in bindings}
    iam.require(
        "Unexpected application bindings",
        ok=len(bindings) == len(actual)
        and owner["pk"] in actual
        and actual <= expected,
    )
    for b in bindings:
        iam.require(
            "Admission binding drift",
            ok=not b.get("user")
            and not b.get("policy")
            and b.get("enabled") is True
            and not b.get("negate")
            and not b.get("failure_result"),
        )
    return actual == expected


def ensure_credentials(credentials: Path) -> None:
    """Seed an absent operator credential from the established shared private input."""
    if not credentials.exists():
        shared = Path.home() / ".config/homelab/openhands/authentik-api-token.json"
        credentials.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = json.loads(shared.read_text())
        write_private(credentials, data)


def verify_backup(receipt_path: Path) -> None:
    """Require the fresh private receipt to match the private encrypted backup on disk."""
    iam.private(receipt_path)
    receipt = json.loads(receipt_path.read_text())
    age = (
        datetime.now(UTC) - datetime.fromisoformat(receipt["observedAt"])
    ).total_seconds()
    backup = Path(receipt["encryptedBackup"])
    iam.private(backup)
    iam.require(
        "Fresh valid encrypted backup required",
        ok=0 <= age <= BACKUP_MAX_AGE_SECONDS
        and hashlib.sha256(backup.read_bytes()).hexdigest() == receipt["sha256"],
    )


def main() -> None:
    """Plan and apply the n8n-only Authentik OIDC client registration.

    When no local credentials file exists, the shared
    operator token (same permission set) is reused via a
    read-only copy. Credential delivery stays operator-only;
    the n8n chart mounts it as env refs.
    """
    p = argparse.ArgumentParser(description=__doc__)
    private = Path.home() / ".config/homelab/n8n-oidc"
    p.add_argument(
        "--credentials", type=Path, default=private / "authentik-api-token.json"
    )
    p.add_argument("--state-dir", type=Path, default=private / "oidc")
    p.add_argument(
        "--backup-receipt", type=Path, default=private / "oidc-backup-receipt.json"
    )
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    a = p.parse_args()
    os.umask(0o077)
    ensure_credentials(a.credentials)
    a.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    iam.require(
        "Unsafe state directory",
        ok=not a.state_dir.is_symlink() and not a.state_dir.stat().st_mode & 0o077,
    )
    lock = os.open(a.state_dir / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    marker = a.state_dir / "uncertain.json"
    file = a.state_dir / "client.json"
    iam.require(
        "Uncertain prior write; inspect manually, do not retry",
        ok=not marker.exists(),
    )
    journal: dict[str, object] | None = None
    if file.exists():
        iam.private(file)
        journal = json.loads(file.read_text())
    api = iam.API(a.credentials)
    owner, settings, provider, app = inspect(api)
    group = iam.one(api, "core/groups/", "name", "app-n8n-user")
    iam.require("Existing n8n group missing", ok=group is not None)
    admitted = False
    if provider or app:
        admitted = validate(api, owner, settings, provider, app, journal)
    else:
        iam.require(
            "Private journal without live identity; stop",
            ok=journal is None,
        )
    context = {
        "application": APP,
        "provider": settings,
        "owner_group": owner["pk"],
        "app_group": group["pk"],
        "admitted": admitted,
        "app_pk": app["pk"] if app else None,
        "existing": bool(provider),
        "tool_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
    if not a.apply:
        print(
            json.dumps(
                {
                    "plan_hash": digest,
                    "creates": int(not admitted) if provider else 4,
                    "allowed_groups": ["homelab-owner", "app-n8n-user"],
                    "existing_identities_modified": False,
                }
            )
        )
        return
    iam.require(
        "Exact fresh plan approval required",
        ok=a.approve_plan_hash == digest,
    )
    if not admitted:
        verify_backup(a.backup_receipt)
        write_private(marker, {"plan_hash": digest})
        api = iam.API(a.credentials, write=True)
    if not provider:
        journal = {
            "status": "pending",
            "client_secret": secrets.token_urlsafe(48),
        }
        write_private(file, journal)
        api = iam.API(a.credentials, write=True)
        created_provider = api.call(
            "POST",
            "providers/oauth2/",
            {**settings, "client_secret": journal["client_secret"]},
        )
        iam.require(
            "Provider creation response malformed",
            ok=isinstance(created_provider, dict),
        )
        provider_record = cast("dict[str, object]", created_provider)
        created_app = api.call(
            "POST", "core/applications/", {**APP, "provider": provider_record["pk"]}
        )
        iam.require(
            "Application creation response malformed", ok=isinstance(created_app, dict)
        )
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
        journal.update(
            status="active", provider_pk=provider_record["pk"], app_pk=app_record["pk"]
        )
        fd = os.open(file, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
        with os.fdopen(fd, "w") as f:
            json.dump(journal, f)
            f.flush()
            os.fsync(f.fileno())
        app = app_record
    if not admitted:
        iam.require("Application record required", ok=app is not None)
        api.call(
            "POST",
            "policies/bindings/",
            {
                "target": cast("dict[str, object]", app)["pk"],
                "group": group["pk"],
                "order": 10,
                "enabled": True,
                "negate": False,
                "failure_result": False,
            },
        )
        owner, settings, provider, app = inspect(api)
        iam.require(
            "Group admission verification failed",
            ok=validate(api, owner, settings, provider, app, journal),
        )
        marker.unlink()
        if context["existing"]:
            print("Verified n8n group admission")
            return
    old = subprocess.check_output(
        [
            "kubectl",
            "--context",
            "Socrat",
            "-n",
            "automation",
            "get",
            "secret",
            "socrat-authentik-n8n",
            "--ignore-not-found",
            "-o",
            "json",
        ]
    )
    if old.strip():
        old = json.loads(old)
        iam.require(
            "Unexpected existing Secret owner",
            ok=old["metadata"].get("labels", {}).get("homelab-app") == "n8n",
        )
    if not isinstance(journal, dict):
        iam.require(
            ok=False, message="Private client journal required before Secret delivery"
        )
        return
    string_data: dict[str, str] = {
        "client-id": CLIENT,
        "client-secret": str(journal["client_secret"]),
    }
    payload: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "socrat-authentik-n8n",
            "namespace": "automation",
            "labels": {"homelab-app": "n8n"},
        },
        "type": "Opaque",
        "stringData": string_data,
    }
    apply = ["kubectl", "--context", "Socrat", "apply", "-f", "-"]
    subprocess.run(apply, input=json.dumps(payload).encode(), check=True)
    print(
        json.dumps(
            {
                "applied": True,
                "application_slug": APP["slug"],
                "client_id": CLIENT,
                "secret": "automation/socrat-authentik-n8n",
                "issuer": "https://auth.socrat.alchemmist.xyz/application/o/n8n/",
                "redirect_uri": as_list(PROVIDER["redirect_uris"])[0],
            }
        )
    )


if __name__ == "__main__":
    main()
