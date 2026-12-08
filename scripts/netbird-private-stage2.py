#!/usr/bin/env python3
"""One-shot private v0.82.0 bootstrap on the owner Kubernetes host.

Run with Python on socrat-0, not against a public endpoint. Requires fresh,
decryption-verified encrypted backups in the private runtime journal. Never
retries a mutation. Local auth stays enabled until a real owner OIDC login and
native API ownership transfer; this tool does not perform that transfer.
"""

import argparse
import datetime
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import cast

Api = Callable[[str, str], "dict[str, object] | list[object] | None"]
BODY_MAX_AGE_SECONDS = 3600

ROOT = Path.home() / ".local/state/netbird-internal-stage"
KUBE = [
    "env",
    "K3S_CONFIG_FILE=/dev/null",
    "kubectl",
    "--kubeconfig",
    "/etc/rancher/k3s/k3s.yaml",
    "-n",
    "netbird-pilot",
]


def require(ok: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not ok:
        raise ValueError(message)


def private(path: Path, data: object) -> None:
    """Write one exclusive owner-only JSON artefact under the private runtime."""
    require(not path.is_symlink(), "private path is a symlink")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def evidence(root: Path, name: str) -> None:
    """Require one fresh, decryption-verified encrypted backup for the stage."""
    data = json.loads((root / "journal" / (name + ".evidence.json")).read_text())
    age = datetime.datetime.now(datetime.UTC) - datetime.datetime.fromisoformat(data["created_at"])
    require(
        data["encrypted"] is True
        and data["decrypt_verified"] is True
        and 0 <= age.total_seconds() < BODY_MAX_AGE_SECONDS
        and Path(data["archive"]).is_file(),
        "fresh verified encrypted backup required",
    )


def settings_body(account: "dict[str, object]") -> "dict[str, object]":
    """Build the reviewed private account settings body."""
    settings = dict(cast("dict[str, object]", account["settings"]))
    settings.update(
        jwt_groups_enabled=True,
        jwt_groups_claim_name="groups",
        jwt_allow_groups=["netbird-pilot-login"],
        groups_propagation_enabled=True,
        peer_login_expiration_enabled=True,
        peer_login_expiration=28800,
        regular_users_view_blocked=True,
    )
    for key in ("embedded_idp_enabled", "local_auth_disabled"):
        settings.pop(key, None)
    return {"settings": settings}


def default_policy(policies: object) -> str:
    """Check the single native Default policy and return its id."""
    require(isinstance(policies, list), "expected only native Default policy")
    items = cast("list[object]", policies)
    require(len(items) == 1, "expected only native Default policy")
    policy = cast("dict[str, object]", items[0])
    rules = cast("list[object]", policy["rules"])
    require(
        policy["name"] == "Default" and policy["enabled"] is True and len(rules) == 1,
        "unexpected default policy",
    )
    rule = cast("dict[str, object]", rules[0])
    require(
        rule["action"] == "accept" and rule["protocol"] == "all" and rule["bidirectional"] is True,
        "unexpected default rule",
    )
    sources = cast("list[object]", rule["sources"])
    destinations = cast("list[object]", rule["destinations"])
    require(
        [cast("dict[str, object]", g)["name"] for g in sources] == ["All"]
        and [cast("dict[str, object]", g)["name"] for g in destinations] == ["All"],
        "unexpected default groups",
    )
    return cast("str", policy["id"])


def run(command: list[str]) -> bytes:
    """Run a fixed kubectl invocation, returning its raw output."""
    return subprocess.check_output(KUBE + command, stderr=subprocess.DEVNULL)


def forward(call: Api, process_slot: "dict[str, object]") -> "dict[str, object]":
    """Start the private port-forward once and wait until the API answers."""
    for _ in range(45):
        pods = json.loads(run(["get", "pods", "-l", "app=netbird-server", "-o", "json"]))["items"]
        running = [
            p
            for p in pods
            if not p["metadata"].get("deletionTimestamp") and p["status"]["phase"] == "Running"
        ]
        if len(running) == 1:
            break
        time.sleep(1)
    else:
        msg = "no unique running server"
        raise ValueError(msg)
    process_slot["process"] = subprocess.Popen(
        [
            *KUBE,
            "port-forward",
            "--address=127.0.0.1",
            "pod/" + running[0]["metadata"]["name"],
            "18081:80",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(30):
        try:
            return cast("dict[str, object]", call("GET", "instance"))
        except urllib.error.URLError:
            time.sleep(1)
    msg = "private port-forward unavailable"
    raise ValueError(msg)


def main() -> None:
    """Bootstrap the private NetBird stage or configure its reviewed IdP connector.

    Each poll after a setup mutation is read-only; setup or
    another mutation is never retried. Waiting for the
    deployment's old pod removal covers the Recreate rollout.
    """
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["bootstrap", "configure-idp"])
    args = parser.parse_args()
    evidence(ROOT, "netbird-pre-stage2")
    journal = ROOT / "journal"
    token: str | None = None
    process_slot: dict[str, object] = {"process": None}

    def api(
        method: str, path: str, body: object | None = None
    ) -> dict[str, object] | list[object] | None:
        """Call the private NetBird API once, never retrying a mutation."""
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Token " + token
        req = urllib.request.Request(
            "http://127.0.0.1:18081/api/" + path,
            method=method,
            headers=headers,
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                raw = response.read()
                payload: dict[str, object] | list[object] | None = json.loads(raw) if raw else None
                return payload
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            raise ValueError(
                "NetBird API rejected " + method + " " + path + " status=" + str(code)
            ) from None

    enabled = False
    try:
        if args.action == "bootstrap":
            require(
                not (journal / "bootstrap.json").exists(),
                "bootstrap journal exists; no replay",
            )
            run(["set", "env", "deploy/server", "NB_SETUP_PAT_ENABLED=true"])
            enabled = True
            time.sleep(4)
            status = forward(api, process_slot)
            require(status.get("setup_required") is True, "instance already claimed")
            password = secrets.token_urlsafe(48)
            private(
                journal / "bootstrap-password.json",
                {"email": "netbird-bootstrap@internal.invalid", "password": password},
            )
            result = cast(
                "dict[str, object]",
                api(
                    "POST",
                    "setup",
                    {
                        "email": "netbird-bootstrap@internal.invalid",
                        "password": password,
                        "name": "Private technical bootstrap",
                        "create_pat": True,
                        "pat_expire_in": 1,
                    },
                ),
            )
            pat = result.get("personal_access_token")
            require(isinstance(pat, str) and pat, "setup did not return PAT; stop")
            token = cast("str", pat)
            private(journal / "bootstrap.json", result)
            accounts = cast("list[dict[str, object]]", api("GET", "accounts"))
            require(len(accounts) == 1, "expected one account")
            require(
                api("GET", "peers") == [] and api("GET", "setup-keys") == [],
                "unexpected peers/setup keys",
            )
            policy_id = default_policy(api("GET", "policies"))
            api("DELETE", "policies/" + policy_id)
            require(api("GET", "policies") == [], "policies not empty")
            desired = settings_body(accounts[0])
            api("PUT", "accounts/" + cast("str", accounts[0]["id"]), desired)
            actual = cast(
                "dict[str, object]",
                cast("list[dict[str, object]]", api("GET", "accounts"))[0]["settings"],
            )
            for key in (
                "jwt_groups_enabled",
                "jwt_groups_claim_name",
                "jwt_allow_groups",
                "groups_propagation_enabled",
                "peer_login_expiration_enabled",
                "peer_login_expiration",
                "regular_users_view_blocked",
            ):
                require(
                    actual[key] == cast("dict[str, object]", desired["settings"])[key],
                    "account settings drift",
                )
            private(
                journal / "bootstrap-complete.json",
                {
                    "account_id": accounts[0]["id"],
                    "policies": [],
                    "peers": [],
                    "setup_keys": [],
                    "local_auth_kept_private": True,
                },
            )
            print(
                "Private bootstrap complete; empty peers/setup keys/policies; "
                "account admission configured"
            )
        else:
            evidence(ROOT, "authentik-pre-stage2")
            token = cast(
                "str",
                json.loads((journal / "bootstrap.json").read_text())["personal_access_token"],
            )
            forward(api, process_slot)
            require(
                api("GET", "identity-providers") == [],
                "identity provider already exists; no replay",
            )
            authroot = Path.home() / ".cache/homelab-authentik"
            runtime = json.loads((authroot / "netbird-oidc-runtime.json").read_text())
            require(
                json.loads((authroot / "netbird-oidc-journal.json").read_text())["status"]
                == "reconciled",
                "Authentik not reconciled",
            )
            body = dict(
                name="Authentik",
                type="authentik",
                issuer="https://auth.socrat.alchemmist.xyz/application/o/netbird-pilot/",
                **runtime,
            )
            result = cast("dict[str, object]", api("POST", "identity-providers", body))
            require(
                len(cast("list[object]", api("GET", "identity-providers"))) == 1,
                "IdP count drift",
            )
            private(
                journal / "identity-provider.json",
                {
                    "id": result["id"],
                    "type": result["type"],
                    "issuer": result["issuer"],
                },
            )
            print("Authentik connector configured; real owner login/transfer not yet accepted")
    finally:
        process = process_slot.get("process")
        if isinstance(process, subprocess.Popen):
            process.terminate()
            process.wait(timeout=10)
        if enabled:
            run(["set", "env", "deploy/server", "NB_SETUP_PAT_ENABLED=false"])
            print("NB_SETUP_PAT_ENABLED=false restored")


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        KeyError,
        TypeError,
    ) as exc:
        print("BLOCKED: stage2 stopped; inspect private journal; no blind write retries")
        raise SystemExit(2) from exc
