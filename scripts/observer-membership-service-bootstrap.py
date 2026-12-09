"""One-time machine membership-reader setup, not human provisioning.

Default is a credential-free desired-policy preview. Applying requires the exact
preview hash and an operator-owned 0700 state directory containing credentials.json.
Existing role/group/user names STOP instead of being adopted or overwritten.
After any partial failure inspect the private progress receipt before retrying.
Credentials are never stored in Git, and existing Secrets are never overwritten or adopted.
"""

import argparse
import hashlib
import json
import os
import pathlib
import urllib.error
import urllib.request
from typing import override

STATE_MODE = 0o700
policy = {
    "role": "homelab-observer-membership-read",
    "permissions": ["authentik_core.view_user", "authentik_core.view_group"],
    "serviceAccount": "svc-observer-membership",
    "token": "homelab-observer-membership",
    "namespaces": ["cattle-system", "wiki"],
    "humanMembershipWrites": False,
}
policy_hash = hashlib.sha256(
    json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--state", type=pathlib.Path)
parser.add_argument("--apply", action="store_true")
parser.add_argument("--approve-policy-sha256")
args = parser.parse_args()
if not args.apply:
    print(
        json.dumps({"desiredPolicy": policy, "approvalPolicySha256": policy_hash, "writes": False})
    )
    raise SystemExit(0)
if args.approve_policy_sha256 != policy_hash or args.state is None:
    msg = "Exact approval hash and private --state required"
    raise SystemExit(msg)
root = args.state
if root.is_symlink():
    msg = "State must be operator-owned mode 0700"
    raise RuntimeError(msg)
if not root.is_dir():
    msg = "State must be operator-owned mode 0700"
    raise RuntimeError(msg)
if root.stat().st_uid != os.geteuid():
    msg = "State must be operator-owned mode 0700"
    raise RuntimeError(msg)
if root.stat().st_mode & 0o777 != STATE_MODE:
    msg = "State must be operator-owned mode 0700"
    raise RuntimeError(msg)
cred: dict[str, object] = json.loads((root / "credentials.json").read_text())
os.umask(0o077)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(self, *_a: object, **_kw: object) -> None:
        """Refuse redirects so credentials are never forwarded."""
        return


http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def api(method: str, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
    """Call the IdP API, retaining HTTP error details in a private file."""
    req = urllib.request.Request(
        "https://auth.socrat.alchemmist.xyz/api/v3/" + path,
        method=method,
        headers={
            "Authorization": "Bearer " + str(cred["authentikToken"]),
            "Content-Type": "application/json",
        },
        data=None if body is None else json.dumps(body).encode(),
    )
    try:
        with http.open(req, timeout=30) as r:
            data = r.read()
            return json.loads(data) if data else {}
    except urllib.error.HTTPError as e:
        data = e.read()
        p = root / "idp-service-last-error.json"
        p.write_bytes(data)
        p.chmod(0o600)
        raise RuntimeError(
            "IdP service provisioning stopped HTTP " + str(e.code) + "; private error retained"
        ) from None


def rows(path: str) -> "list[dict[str, object]]":
    """Collect IdP results and fail if pagination does not finish within 100 pages."""
    out: list[dict[str, object]] = []
    for page in range(1, 101):
        d = api("GET", path + ("&" if "?" in path else "?") + "page_size=100&page=" + str(page))
        out += cast("list[dict[str, object]]", d["results"])
        pagination = cast("dict[str, object]", d["pagination"])
        if not pagination.get("next"):
            return out
    msg = "Incomplete pagination"
    raise RuntimeError(msg)


from typing import cast

name = "homelab-observer-membership-read"
if [r for r in rows("rbac/roles/") if r["name"] == name]:
    msg = "Role collision; inspect before retry"
    raise RuntimeError(msg)
if [r for r in rows("core/groups/") if r["name"] == name]:
    msg = "Group collision; inspect before retry"
    raise RuntimeError(msg)
if [
    u
    for u in rows("core/users/?username=svc-observer-membership")
    if u["username"] == "svc-observer-membership"
]:
    msg = "Service identity collision"
    raise RuntimeError(msg)
p = root / "idp-service-progress.json"
state: dict[str, object] = {"state": "applying"}
p.write_text(json.dumps(state))
p.chmod(0o600)
role = api("POST", "rbac/roles/", {"name": name})
state["role"] = role["pk"]
p.write_text(json.dumps(state))
api(
    "POST",
    "rbac/permissions/assigned_by_roles/" + str(role["pk"]) + "/assign/",
    {"permissions": ["authentik_core.view_user", "authentik_core.view_group"]},
)
g = api(
    "POST",
    "core/groups/",
    {
        "name": name,
        "is_superuser": False,
        "roles": [role["pk"]],
        "parents": [],
        "attributes": {"homelab_observer_membership_reader": 1},
    },
)
state["group"] = g["pk"]
p.write_text(json.dumps(state))
u = api(
    "POST",
    "core/users/",
    {
        "username": "svc-observer-membership",
        "name": "Observer membership reader (machine)",
        "type": "service_account",
        "path": "services/observer",
        "is_active": True,
        "groups": [g["pk"]],
        "attributes": {"homelab_observer_membership_reader": 1},
    },
)
state["user"] = u["pk"]
p.write_text(json.dumps(state))
t = api(
    "POST",
    "core/tokens/",
    {
        "identifier": "homelab-observer-membership",
        "intent": "api",
        "user": u["pk"],
        "expiring": False,
        "description": "Read users/groups only for native observer membership freshness",
    },
)
key = api("GET", "core/tokens/homelab-observer-membership/view_key/")["key"]
token_key = cast("str", key)
p2 = root / "membership-reader-token"
p2.write_text(key)
p2.chmod(0o600)
for path in [
    "core/users/?username=observer-acceptance-20261107",
    "core/groups/?name=homelab-observer",
]:
    req = urllib.request.Request(
        "https://auth.socrat.alchemmist.xyz/api/v3/" + path,
        headers={"Authorization": "Bearer " + token_key},
    )
    with http.open(req, timeout=30) as r:
        d: dict[str, object] = json.load(r)
        if not d["results"]:
            msg = "Scoped service read returned no data"
            raise RuntimeError(msg)
state["state"] = "configured"
p.write_text(json.dumps(state))
print(
    "READ_ONLY_MEMBERSHIP_SERVICE_CONFIGURED",
    {
        "role": role["pk"],
        "service_user": u["pk"],
        "permissions": ["authentik_core.view_user", "authentik_core.view_group"],
        "human_roles_changed": False,
        "can_write_idp": False,
    },
)

import base64
import subprocess

k = ["/usr/local/bin/kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml"]
for namespace in cast("list[str]", policy["namespaces"]):
    result = subprocess.run(
        [
            *k,
            "-n",
            namespace,
            "get",
            "secret",
            "observer-membership-reader",
            "--ignore-not-found",
            "-o",
            "name",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        msg = "Secret collision; inspect private receipts"
        raise RuntimeError(msg)
    if result.stdout.strip():
        msg = "Secret collision; inspect private receipts"
        raise RuntimeError(msg)
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "observer-membership-reader",
            "namespace": namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "homelab-identity",
                "homelab.alchemmist.xyz/purpose": "observer-membership-read",
            },
        },
        "type": "Opaque",
        "data": {"token": base64.b64encode(token_key.encode()).decode()},
    }
    result = subprocess.run(
        [*k, "create", "-f", "-"],
        input=json.dumps(secret),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        msg = "Scoped Secret creation failed; inspect private receipts"
        raise RuntimeError(msg)
print("READ_ONLY_MEMBERSHIP_SECRETS_INSTALLED", policy["namespaces"])
