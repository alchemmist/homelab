"""Explicit native OIDC rollout. Back up configuration privately; never log secrets.

Each service branch keeps its own guarantees. Harbor migrates through its
supported CONFIG_OVERWRITE_JSON, which is authoritative configuration and
avoids resetting a human admin password merely to migrate authentication;
active pre-existing non-admin local identities are refused rather than
orphaned, the deployment's env entry is replaced (never merging value and
valueFrom for the same key) and the public systeminfo readback follows the
rollout to confirm the activated configuration, which contains no OIDC
client secret. Grafana's public key/value settings were generated from the
committed YAML by Ansible, avoiding a PyYAML dependency on the remote
machine. Open WebUI links reviewed users through the application's own
model method so only exact-ID linking happens. Rancher's webhook correctly
makes existing principalIds immutable, and the rollout does not bypass it:
it creates a separate external identity mirroring only the reviewed local
user's Rancher-managed grants and keeps the local break-glass account; the
authconfig write re-reads its dependencies immediately beforehand, because
Kubernetes cannot make this a multi-resource transaction and the authconfig
UID/RV tests protect the admission list against concurrent edits, including
changes since the backup.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import cast

root = Path(sys.argv[1])
service = sys.argv[2]
kube = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml"]
clients = {} if service == "monori" else json.loads((root / "oidc-clients.json").read_text())


def private_save(path: Path, data: object) -> None:
    """Persist ``data`` to ``path`` once with owner-only permissions.

    The write stays private (mode 0600, create-exclusive) and never
    overwrites an already-saved pre-change backup.
    """
    if path.exists():
        return
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def kubectl(args: list[str], body: object = None) -> str:
    """Run one kubectl invocation and return its standard output.

    A non-zero exit is a single opaque error: failure details are suppressed
    to protect configuration and secrets from landing in logs.
    """
    result = subprocess.run(
        kube + args,
        input=json.dumps(body) if body is not None else None,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        msg_0 = "Kubernetes operation failed; details suppressed to protect configuration"
        raise RuntimeError(msg_0)
    return result.stdout


def idp(method: str, path: str, payload: object = None) -> object:
    """Call the Authentik API with the deployment token and decode the response.

    The bearer token is read from the private runtime credentials file and
    sent in one request; it is never printed or logged.
    """
    runtime = json.loads((root / "credentials.json").read_text())
    request = urllib.request.Request(
        "https://auth.socrat.alchemmist.xyz/api/v3/" + path,
        method=method,
        headers={
            "Authorization": "Bearer " + runtime["AUTHENTIK_BOOTSTRAP_TOKEN"],
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
        return json.loads(data) if data else None


def reviewed_user(username: str, account: dict[str, object]) -> dict[str, object]:
    """Return the exactly one reviewed Authentik user record.

    Any duplicate match or Authentik UUID mismatch is a hard error: no
    relinking of a reviewed oidc subject is allowed.
    """
    from urllib.parse import urlencode

    response = cast(
        "dict[str, object]",
        idp("GET", "core/users/?" + urlencode({"username": username})),
    )
    users = cast("list[dict[str, object]]", response["results"])
    exact = [u for u in users if u["username"] == username]
    if len(exact) != 1 or exact[0]["uuid"] != account.get("idpUserUuid"):
        msg = "Reviewed Authentik subject mismatch; no relinking allowed"
        raise RuntimeError(msg)
    return exact[0]


if service == "harbor":
    users = kubectl(
        [
            "-n",
            "harbor",
            "exec",
            "harbor-database-0",
            "-c",
            "database",
            "--",
            "psql",
            "-U",
            "postgres",
            "-d",
            "registry",
            "-Atc",
            "SELECT u.username FROM harbor_user u WHERE u.deleted=false "
            "AND u.username <> 'admin' AND NOT EXISTS "
            "(SELECT 1 FROM oidc_user o WHERE o.user_id=u.user_id);",
        ]
    )
    if users.strip():
        msg = "Active non-admin Harbor identities require explicit migration review"
        raise RuntimeError(msg)
    previous = json.loads(
        kubectl(["-n", "harbor", "get", "deployment", "harbor-core", "-o", "json"])
    )
    private_save(root / "harbor-core-before-oidc.json", previous)
    config = {
        "self_registration": False,
        "project_creation_restriction": "adminonly",
        "auth_mode": "oidc_auth",
        "oidc_name": "Authentik",
        "oidc_endpoint": "https://auth.socrat.alchemmist.xyz/application/o/harbor/",
        "oidc_client_id": clients["harbor"]["client_id"],
        "oidc_client_secret": clients["harbor"]["client_secret"],
        "oidc_scope": "openid,profile,email,groups",
        "oidc_user_claim": "preferred_username",
        "oidc_groups_claim": "groups",
        "oidc_admin_group": "homelab-owner",
        "oidc_verify_cert": True,
        "oidc_auto_onboard": True,
    }
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "socrat-authentik-harbor", "namespace": "harbor"},
        "type": "Opaque",
        "stringData": {"config-json": json.dumps(config)},
    }
    kubectl(["apply", "-f", "-"], secret)
    containers = previous["spec"]["template"]["spec"]["containers"]
    core = next(c for c in containers if c["name"] == "core")
    env = [e for e in core.get("env", []) if e["name"] != "CONFIG_OVERWRITE_JSON"]
    env.append(
        {
            "name": "CONFIG_OVERWRITE_JSON",
            "valueFrom": {
                "secretKeyRef": {"name": "socrat-authentik-harbor", "key": "config-json"}
            },
        }
    )
    patch = [
        {
            "op": "replace",
            "path": "/spec/template/spec/containers/" + str(containers.index(core)) + "/env",
            "value": env,
        }
    ]
    kubectl(
        [
            "-n",
            "harbor",
            "patch",
            "deployment",
            "harbor-core",
            "--type=json",
            "--patch",
            json.dumps(patch),
        ]
    )
    kubectl(["-n", "harbor", "rollout", "status", "deployment/harbor-core", "--timeout=300s"])
    with urllib.request.urlopen(
        "https://harbor.socrat.alchemmist.xyz/api/v2.0/systeminfo", timeout=30
    ) as r:
        after = json.load(r)
    if after["auth_mode"] != "oidc_auth":
        msg = "Harbor OIDC config did not activate"
        raise RuntimeError(msg)
    print("Harbor OIDC configured via supported override; local admin password unchanged")
elif service == "grafana":
    public = json.loads((root / "grafana-public-env.json").read_text())
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "socrat-authentik-grafana", "namespace": "cattle-monitoring-system"},
        "type": "Opaque",
        "stringData": {"client-secret": clients["grafana"]["client_secret"]},
    }
    kubectl(["apply", "-f", "-"], secret)
    deployment = "kube-prometheus-stack-grafana"
    previous = json.loads(
        kubectl(["-n", "cattle-monitoring-system", "get", "deployment", deployment, "-o", "json"])
    )
    private_save(root / "grafana-deployment-before-oidc.json", previous)
    container = next(
        c for c in previous["spec"]["template"]["spec"]["containers"] if c["name"] == "grafana"
    )
    env = [{"name": k, "value": str(v)} for k, v in public.items()]
    env.append(
        {
            "name": "GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET",
            "valueFrom": {
                "secretKeyRef": {"name": "socrat-authentik-grafana", "key": "client-secret"}
            },
        }
    )
    grafana_patch = {
        "spec": {"template": {"spec": {"containers": [{"name": container["name"], "env": env}]}}}
    }
    kubectl(
        [
            "-n",
            "cattle-monitoring-system",
            "patch",
            "deployment",
            deployment,
            "--type=strategic",
            "--patch",
            json.dumps(grafana_patch),
        ]
    )
    kubectl(
        [
            "-n",
            "cattle-monitoring-system",
            "rollout",
            "status",
            "deployment/" + deployment,
            "--timeout=300s",
        ]
    )
    print(
        "Grafana OIDC button configured without removing local/anonymous access; "
        "browser validation pending"
    )
elif service == "open-webui":
    accounts = json.loads((root / "account-mappings.json").read_text())
    links = []
    for username, account in accounts.items():
        user = reviewed_user(username, account)
        links.append(
            {"id": account["openWebuiUserId"], "email": account["email"], "sub": user["uuid"]}
        )
    code = """import asyncio,json,sys
from open_webui.models.users import Users
async def main():
 for link in json.load(sys.stdin):
  user=await Users.get_user_by_id(link['id'])
  if not user or user.email!=link['email']:raise RuntimeError('Reviewed WebUI identity mismatch')
  old=(user.oauth or {}).get('oidc',{})
  if old.get('sub') not in [None,link['sub']]:raise RuntimeError('Existing OAuth subject differs')
  await Users.update_user_oauth_by_id(user.id,'oidc',link['sub'])
asyncio.run(main())"""
    kubectl(
        [
            "-n",
            "llm",
            "exec",
            "-i",
            "deployment/open-webui",
            "-c",
            "open-webui",
            "--",
            "python",
            "-c",
            code,
        ],
        links,
    )
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "socrat-authentik-webui", "namespace": "llm"},
        "type": "Opaque",
        "stringData": {"client-secret": clients["open-webui"]["client_secret"]},
    }
    kubectl(["apply", "-f", "-"], secret)
    previous = json.loads(kubectl(["-n", "llm", "get", "deployment", "open-webui", "-o", "json"]))
    private_save(root / "webui-deployment-before-oidc.json", previous)
    public = json.loads((root / "open-webui-env.json").read_text())
    env = [{"name": k, "value": str(v)} for k, v in public.items()]
    env.append(
        {
            "name": "OAUTH_CLIENT_SECRET",
            "valueFrom": {
                "secretKeyRef": {"name": "socrat-authentik-webui", "key": "client-secret"}
            },
        }
    )
    webui_patch = {
        "spec": {"template": {"spec": {"containers": [{"name": "open-webui", "env": env}]}}}
    }
    kubectl(
        [
            "-n",
            "llm",
            "patch",
            "deployment",
            "open-webui",
            "--type=strategic",
            "--patch",
            json.dumps(webui_patch),
        ]
    )
    kubectl(["-n", "llm", "rollout", "status", "deployment/open-webui", "--timeout=600s"])
    print(
        "Open WebUI native OIDC configured; exact UUID links preserve users/chats; "
        "no email-based merging"
    )
elif service == "rancher":
    from observer_admission import authconfig_patch, retain_observer

    accounts = json.loads((root / "account-mappings.json").read_text())
    original = json.loads(
        kubectl(["get", "authconfigs.management.cattle.io", "genericoidc", "-o", "json"])
    )
    private_save(root / "rancher-authconfig-before-oidc.json", original)
    all_users = json.loads(kubectl(["get", "users.management.cattle.io", "-o", "json"]))["items"]
    allowed = []
    for username, account in accounts.items():
        user = reviewed_user(username, account)
        principal = "genericoidc_user://" + cast("str", user["uuid"])
        user_id = account["rancherUserId"]
        import hashlib

        external_id = account.get("rancherOidcUserId", "u-authentik-" + username)
        collision = [u for u in all_users if principal in u.get("principalIds", [])]
        if any(u["metadata"]["name"] not in [user_id, external_id] for u in collision):
            msg = "OIDC principal belongs to an unexpected Rancher user"
            raise RuntimeError(msg)
        existing = next(u for u in all_users if u["metadata"]["name"] == user_id)
        private_save(root / ("rancher-user-" + user_id + "-before-oidc.json"), existing)
        if collision:
            external_id = collision[0]["metadata"]["name"]
        elif not any(u["metadata"]["name"] == external_id for u in all_users):
            external = {
                "apiVersion": "management.cattle.io/v3",
                "kind": "User",
                "metadata": {
                    "name": external_id,
                    "labels": {"app.kubernetes.io/managed-by": "homelab-identity"},
                },
                "username": username,
                "displayName": account["name"] + " (Authentik)",
                "enabled": True,
                "principalIds": [principal],
            }
            kubectl(["create", "-f", "-"], external)
        else:
            msg = "External Rancher username exists with another principal"
            raise RuntimeError(msg)
        for kind in [
            "globalrolebindings",
            "clusterroletemplatebindings",
            "projectroletemplatebindings",
        ]:
            resource = kind + ".management.cattle.io"
            bindings = json.loads(kubectl(["get", resource, "-A", "-o", "json"]))["items"]
            desired = set()
            for binding in bindings:
                if binding.get("userName") != user_id:
                    continue
                old_name = binding["metadata"]["name"]
                new_name = (
                    account.get("rancherBindingPrefix", "identity-" + username + "-")
                    + hashlib.sha256(old_name.encode()).hexdigest()[:16]
                )
                namespace = binding["metadata"].get("namespace")
                desired.add((namespace, new_name))
                manifest = {
                    "apiVersion": binding["apiVersion"],
                    "kind": binding["kind"],
                    "metadata": {
                        "name": new_name,
                        "labels": {
                            "app.kubernetes.io/managed-by": "homelab-identity",
                            "homelab.alchemmist.xyz/identity-user": username,
                        },
                    },
                    "userName": external_id,
                }
                if namespace:
                    manifest["metadata"]["namespace"] = namespace
                for field in ["globalRoleName", "roleTemplateName", "clusterName", "projectName"]:
                    if field in binding:
                        manifest[field] = binding[field]
                kubectl(["apply", "-f", "-"], manifest)
            for binding in bindings:
                labels = binding["metadata"].get("labels", {})
                key = (binding["metadata"].get("namespace"), binding["metadata"]["name"])
                if (
                    labels.get("app.kubernetes.io/managed-by") == "homelab-identity"
                    and labels.get("homelab.alchemmist.xyz/identity-user") == username
                    and key not in desired
                ):
                    args = ["delete", resource, key[1]]
                    if key[0]:
                        args += ["-n", key[0]]
                    kubectl(args)
        allowed.append(principal)
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "genericoidcconfig-clientsecret", "namespace": "cattle-global-data"},
        "type": "Opaque",
        "stringData": {"clientsecret": clients["rancher"]["client_secret"]},
    }
    kubectl(["apply", "-f", "-"], secret)
    settings = {
        "enabled": True,
        "type": "genericOIDCConfig",
        "accessMode": "restricted",
        "allowedPrincipalIds": allowed,
        "clientId": clients["rancher"]["client_id"],
        "clientSecret": "cattle-global-data:genericoidcconfig-clientsecret",
        "issuer": "https://auth.socrat.alchemmist.xyz/application/o/rancher/",
        "rancherUrl": "https://rancher.socrat.alchemmist.xyz/verify-auth",
        "rancherApiHost": "https://rancher.socrat.alchemmist.xyz",
        "scope": "openid profile email",
        "groupsClaim": "groups",
        "nameClaim": "preferred_username",
        "emailClaim": "email",
        "groupSearchEnabled": False,
        "clientAuthenticatedSearch": False,
        "pkceMethod": "S256",
    }
    roles = json.loads(kubectl(["get", "globalroles.management.cattle.io", "-o", "json"]))["items"]
    ttl = json.loads(
        kubectl(
            ["get", "settings.management.cattle.io", "auth-user-session-ttl-minutes", "-o", "json"]
        )
    )
    settings["allowedPrincipalIds"] = retain_observer(original, allowed, roles, ttl)
    kubectl(
        [
            "patch",
            "authconfigs.management.cattle.io",
            "genericoidc",
            "--type=json",
            "--patch",
            json.dumps(authconfig_patch(original, settings)),
        ]
    )
    print(
        "Rancher native OIDC enabled; UUID-bound external identities mirror reviewed grants; "
        "local emergency identities preserved"
    )
elif service == "wiki":
    import secrets

    accounts = json.loads((root / "account-mappings.json").read_text())
    subject_links = {}
    subject_roles = {}
    for name, account in accounts.items():
        if "wikiUserId" not in account:
            continue
        user = reviewed_user(name, account)
        subject = user["uuid"]
        subject_links[subject] = account["wikiUserId"]
        subject_roles[subject] = account["wikiRole"]
    previous = kubectl(
        ["-n", "wiki", "get", "secret", "socrat-authentik-wiki", "--ignore-not-found", "-o", "json"]
    )
    existing = json.loads(previous) if previous.strip() else None
    if existing:
        state_key = base64.b64decode(existing["data"]["WIKI_OIDC_SESSION_SECRET"]).decode()
    else:
        state_key = secrets.token_urlsafe(48)
    data = {
        "UVICORN_ACCESS_LOG": "false",
        "WIKI_OIDC_ISSUER": "https://auth.socrat.alchemmist.xyz/application/o/wiki/",
        "WIKI_OIDC_CLIENT_ID": clients["wiki"]["client_id"],
        "WIKI_OIDC_CLIENT_SECRET": clients["wiki"]["client_secret"],
        "WIKI_OIDC_SESSION_SECRET": state_key,
        "WIKI_OIDC_LOCAL_OWNER_IDS": json.dumps([accounts["alchemmist"]["wikiUserId"]]),
        "WIKI_OIDC_GROUP_ROLES": json.dumps(
            {
                "homelab-owner": "admin",
                "homelab-project-maintainer": "editor",
                "homelab-observer": "reader",
                "app-wiki-reader": "reader",
                "app-wiki-editor": "editor",
            }
        ),
        "WIKI_OIDC_LINKS": json.dumps(subject_links),
        "WIKI_OIDC_SUBJECT_ROLES": json.dumps(subject_roles),
    }
    kubectl(
        ["apply", "-f", "-"],
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "socrat-authentik-wiki", "namespace": "wiki"},
            "type": "Opaque",
            "stringData": data,
        },
    )
    old_data = (
        {k: base64.b64decode(v).decode() for k, v in existing.get("data", {}).items()}
        if existing
        else {}
    )
    if existing and old_data != data:
        deployment = json.loads(
            kubectl(["-n", "wiki", "get", "deployment", "wiki-runtime-wiki", "-o", "json"])
        )
        if any(
            e.get("secretRef", {}).get("name") == "socrat-authentik-wiki"
            for c in deployment["spec"]["template"]["spec"]["containers"]
            for e in c.get("envFrom", [])
        ):
            kubectl(["-n", "wiki", "rollout", "restart", "deployment/wiki-runtime-wiki"])
            kubectl(
                [
                    "-n",
                    "wiki",
                    "rollout",
                    "status",
                    "deployment/wiki-runtime-wiki",
                    "--timeout=600s",
                ]
            )
    print(
        "Wiki OIDC Secret reconciled; exact reviewed subjects, "
        "owner-only local fallback; no password reset"
    )
elif service == "monori":
    from monori_oidc import configure_monori

    client_secret = configure_monori(root, idp)
    kubectl(
        ["apply", "--server-side", "--field-manager=monori-oidc", "-f", "-"],
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "monori-oidc", "namespace": "monori"},
            "type": "Opaque",
            "data": {"client-secret": base64.b64encode(client_secret.encode()).decode()},
        },
    )
    print("Monori confidential client Secret reconciled")
elif service == "lms":
    kubectl(
        ["apply", "-f", "-"],
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "socrat-authentik-lms", "namespace": "lms"},
            "type": "Opaque",
            "stringData": {
                "client-id": clients["lms"]["client_id"],
                "client-secret": clients["lms"]["client_secret"],
            },
        },
    )
    print("LMS OIDC secret reconciled; Authentik remains the only identity provider")
else:
    msg = "Unsupported integration"
    raise SystemExit(msg)
