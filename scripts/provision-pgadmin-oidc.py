#!/usr/bin/env python3
"""Register only pgAdmin's native Authentik OIDC client.

Default GET-only plan. No users, memberships, flows, outposts or other apps change.
Apply requires the exact plan hash and a fresh encrypted identity backup receipt.
Credentials stay in private operator files and the postgres-namespace OIDC Secret.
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
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, cast

ROOT = Path(__file__).resolve().parents[1]
LOAD_ERROR = "IAM client module could not be loaded"
spec = importlib.util.spec_from_file_location("iam", ROOT / "scripts/spi-queue-oidc.py")
if spec is None or spec.loader is None:
    raise RuntimeError(LOAD_ERROR)
iam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iam)
ADMISSION_GROUP = "homelab-owner"
HOST = "pg.socrat.alchemmist.xyz"
CLIENT = "socrat-pgadmin"
COOKIE_SECRET_BYTES = 32
BACKUP_MAX_AGE_SECONDS = 3600
APP: "dict[str, object]" = {
    "name": "pgAdmin",
    "slug": "pgadmin",
    "group": "Socrat",
    "meta_launch_url": "https://" + HOST + "/",
    "policy_engine_mode": "any",
    "meta_description": "Owner-only PostgreSQL administration.",
}
PROVIDER: "dict[str, object]" = {
    "name": "homelab-pgadmin",
    "client_id": CLIENT,
    "client_type": "confidential",
    "sub_mode": "user_uuid",
    "grant_types": ["authorization_code", "refresh_token"],
    "include_claims_in_id_token": True,
    "access_token_validity": "minutes=5",
    "refresh_token_validity": "hours=8",
    "issuer_mode": "per_provider",
    "redirect_uris": [{"matching_mode": "strict", "url": "https://" + HOST + "/oauth2/authorize"}],
}


class IamClient(Protocol):
    """The read/list/write surface of the shared iam API client."""

    def rows(self, path: str) -> "list[dict[str, object]]":
        """Collect all rows for an API path."""
        ...

    def call(self, method: str, path: str, value: object = None) -> object:
        """Call the pinned native API once."""
        ...


def as_list(payload: object) -> list[str | object]:
    """Narrow a JSON array before ordering or membership comparison."""
    if not isinstance(payload, list):
        reason = "Expected a JSON array in the reviewed provider payload"
        raise TypeError(reason)
    return payload


def check(ok: object, message: str) -> None:
    """Forward a checked precondition to the shared iam gate."""
    iam.require(message, ok=ok)


def encode_cookie_secret(raw: bytes) -> str:
    """Encode the OAuth2-proxy cookie key with Go RawURLEncoding.

    oauth2-proxy SecretBytes uses Go RawURLEncoding, not
    standard base64.
    """
    check(len(raw) == COOKIE_SECRET_BYTES, "Cookie key must contain exactly32 bytes")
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
    owner_entry = iam.one(api, "core/groups/", "name", ADMISSION_GROUP)
    check(owner_entry is not None, "Existing owner group missing")
    owner = cast("dict[str, object]", owner_entry)
    if ADMISSION_GROUP == "pgadmin-wishlist-reader":
        user = iam.one(api, "core/users/", "username", "antropophag")
        check(
            isinstance(user, dict)
            and user.get("is_active") is True
            and bool(user.get("email"))
            and owner.get("is_superuser") is False
            and all(not owner[k] for k in ("roles", "parents", "children"))
            and owner.get("users") == [user["pk"]],
            "Expected isolated Wishlist group with only active antropophag",
        )
    flows: dict[str, dict[str, object]] = {}
    for key, value in iam.FLOWS.items():
        entry = iam.one(api, "flows/instances/", "slug", value)
        check(entry is not None, "Existing authentication/consent/invalidation flow missing")
        flows[key] = cast("dict[str, object]", entry)
    signing_entry = iam.one(
        api, "crypto/certificatekeypairs/", "name", "authentik Self-signed Certificate"
    )
    check(signing_entry is not None, "Existing signing key missing")
    signing = cast("dict[str, object]", signing_entry)
    mappings = api.rows("propertymappings/provider/scope/")
    selected = []
    for scope in ["openid", "profile", "email", "offline_access"]:
        found = [
            v
            for v in mappings
            if v.get("managed") == "goauthentik.io/providers/oauth2/scope-" + scope
        ]
        check(len(found) == 1, "Missing/ambiguous standard scope: " + scope)
        selected.append(found[0]["pk"])
    groups = [
        v for v in mappings if v.get("name") == "homelab-groups" and v.get("scope_name") == "groups"
    ]
    check(
        len(groups) == 1
        and groups[0].get("expression")
        == 'return {"groups": [group.name for group in request.user.ak_groups.all()]}',
        "Groups mapping drift",
    )
    settings: dict[str, object] = {
        **PROVIDER,
        "signing_key": signing["pk"],
        "property_mappings": [*selected, groups[0]["pk"]],
        **{key: value["pk"] for key, value in flows.items()},
    }
    provider = iam.one(api, "providers/oauth2/", "name", PROVIDER["name"])
    by_client = iam.one(api, "providers/oauth2/", "client_id", CLIENT)
    check((provider or {}).get("pk") == (by_client or {}).get("pk"), "Client-id collision")
    app = iam.one(api, "core/applications/", "slug", APP["slug"])
    return owner, settings, provider, app


def validate(
    api: IamClient,
    owner: "dict[str, object]",
    settings: "dict[str, object]",
    provider: "dict[str, object] | None",
    app: "dict[str, object] | None",
    journal: "dict[str, object] | None",
    extra_groups: Iterable[object] = (),
) -> None:
    """Compare the live identity against the reviewed plan or refuse."""
    refusal = "Partial identity or missing private journal; no adoption/reset"
    if provider is None or app is None or journal is None:
        check(ok=False, message=refusal)
        return
    check(journal.get("status") == "active", refusal)
    for key, value in settings.items():
        actual: object = provider.get(key)
        expected_value: object = value
        if key in ["property_mappings", "grant_types"]:
            actual = sorted(as_list(actual), key=str)
            expected_value = sorted(as_list(value), key=str)
        elif key == "redirect_uris":
            actual = iam.canonical_redirects(as_list(actual))
            expected_value = iam.canonical_redirects(as_list(value))
        check(actual == expected_value, "OIDC provider drift: " + key)
    check(
        provider["pk"] == journal["provider_pk"] and str(app["pk"]) == str(journal["app_pk"]),
        "Identity ownership drift",
    )
    drift = "Client-secret drift; no rotation"
    provider_secret = provider.get("client_secret", "")
    journal_secret = journal.get("client_secret", "")
    check(isinstance(provider_secret, str) and isinstance(journal_secret, str), drift)
    check(
        secrets.compare_digest(cast("str", provider_secret), cast("str", journal_secret)),
        drift,
    )
    check(
        app.get("provider") == provider["pk"] and all(app.get(k) == v for k, v in APP.items()),
        "Application drift",
    )
    bindings = api.rows("policies/bindings/?target=" + str(app["pk"]))
    expected = {owner["pk"], *extra_groups}
    check(
        len(bindings) == len(expected) and {b.get("group") for b in bindings} == expected,
        "Unexpected application bindings",
    )
    for b in bindings:
        check(
            not b.get("user")
            and not b.get("policy")
            and b.get("enabled") is True
            and not b.get("negate")
            and not b.get("failure_result"),
            "Admission binding drift",
        )


def pgadmin_reader_binding(api: IamClient, app: object) -> "dict[str, object]":
    """Return the optional read-only admission binding for pgAdmin."""
    if not isinstance(app, dict):
        reason = "pgAdmin application identity required"
        raise TypeError(reason)
    reader = iam.one(api, "core/groups/", "name", "pgadmin-reader")
    if not isinstance(reader, dict):
        return {}
    check(
        reader["is_superuser"] is False
        and all(not reader[k] for k in ("roles", "parents", "children")),
        "Unexpected privileged pgAdmin reader group",
    )
    bindings = api.rows("policies/bindings/?target=" + str(app["pk"]))
    return (
        {"pgadmin-reader": reader["pk"]}
        if any(b.get("group") == reader["pk"] for b in bindings)
        else {}
    )


def main(
    namespace: str = "postgres",
    extra_bindings: "Callable[[IamClient, object], dict[str, object]]" = lambda *_args: {},
) -> None:
    """Plan and apply the pgAdmin-only Authentik OIDC client registration.

    The private journal already exists with mode 0600 and is
    written without following symlinks. Credential delivery is
    operator-only; never expose it to database clients.
    """
    slug = str(APP["slug"])
    secret_name = slug + "-oidc"
    p = argparse.ArgumentParser(description=__doc__)
    private = Path.home() / ".config/homelab" / slug
    p.add_argument("--credentials", type=Path, default=private / "authentik-api-token.json")
    p.add_argument("--state-dir", type=Path, default=private / "oidc")
    p.add_argument("--backup-receipt", type=Path, default=private / "oidc-backup-receipt.json")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    a = p.parse_args()
    os.umask(0o077)
    a.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(
        not a.state_dir.is_symlink() and not a.state_dir.stat().st_mode & 0o077,
        "Unsafe state directory",
    )
    lock = os.open(a.state_dir / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    marker = a.state_dir / "uncertain.json"
    file = a.state_dir / "client.json"
    check(not marker.exists(), "Uncertain prior write; inspect manually, do not retry")
    journal: dict[str, object] | None = None
    if file.exists():
        iam.private(file)
        journal = json.loads(file.read_text())
    api = iam.API(a.credentials)
    owner, settings, provider, app = inspect(api)
    extra = extra_bindings(api, app) if app else {}
    if provider or app:
        validate(api, owner, settings, provider, app, journal, extra.values())
    else:
        check(journal is None, "Private journal without live identity; stop")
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
                    "allowed_groups": [ADMISSION_GROUP, *extra],
                    "existing_identities_modified": False,
                }
            )
        )
        return
    check(a.approve_plan_hash == digest, "Exact fresh plan approval required")
    if not provider:
        iam.private(a.backup_receipt)
        receipt = json.loads(a.backup_receipt.read_text())
        age = (datetime.now(UTC) - datetime.fromisoformat(receipt["observedAt"])).total_seconds()
        backup = Path(receipt["encryptedBackup"])
        iam.private(backup)
        check(
            0 <= age <= BACKUP_MAX_AGE_SECONDS
            and hashlib.sha256(backup.read_bytes()).hexdigest() == receipt["sha256"],
            "Fresh valid encrypted backup required",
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
        check(isinstance(created_provider, dict), "Provider creation response malformed")
        provider_record = cast("dict[str, object]", created_provider)
        created_app = api.call(
            "POST", "core/applications/", {**APP, "provider": provider_record["pk"]}
        )
        check(isinstance(created_app, dict), "Application creation response malformed")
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
    output = subprocess.check_output(
        [
            "kubectl",
            "--context",
            "Socrat",
            "-n",
            namespace,
            "get",
            "secret",
            secret_name,
            "--ignore-not-found",
            "-o",
            "json",
        ]
    )
    old = json.loads(output) if output.strip() else None
    if old:
        check(
            old.get("metadata", {}).get("labels", {}).get("homelab-app") == slug,
            "Unexpected existing Secret owner",
        )
    if not isinstance(journal, dict):
        check(ok=False, message="Private client journal required before Secret delivery")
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
            "name": secret_name,
            "namespace": namespace,
            "labels": {"homelab-app": slug},
        },
        "type": "Opaque",
        "stringData": string_data,
    }
    if old:
        for name, value in string_data.items():
            encoded = old.get("data", {}).get(name, "")
            check(
                isinstance(encoded, str)
                and secrets.compare_digest(base64.b64decode(encoded), value.encode()),
                "Runtime Secret drift; no silent rotation",
            )
    else:
        subprocess.run(
            ["kubectl", "--context", "Socrat", "create", "-f", "-"],
            input=json.dumps(payload).encode(),
            stdout=subprocess.DEVNULL,
            check=True,
        )
    ready = slug + " OIDC ready: validated group admission; OIDC Secret delivered; values withheld"
    print(ready)


if __name__ == "__main__":
    try:
        main(extra_bindings=pgadmin_reader_binding)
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
