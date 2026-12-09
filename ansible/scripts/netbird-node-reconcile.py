#!/usr/bin/env python3
"""Inventory-driven existing-cluster NetBird onboarding.

Plan by default; apply only with an explicit reviewed decision. Workloads stay
exclusively owned by Argo CD.

Run on the trusted K3s controller. Never log API bodies, credentials or subprocess
output. Persistent cluster/node/PVC/deployment/peer bindings prohibit replacement
or re-enrollment by friendly name. Uncertain writes stop for operator inspection.
"""

import argparse
import fcntl
import http.client
import ipaddress
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple, cast, override

NS = "netbird-host-peers"
ROUTER_METRIC = 80
ADMIN = "netbird-internal-admins"
DEST = "netbird-node-agents"
NETWORK = "wireguard-internal"
SERVICE = "homelab-netbird-node-automation"
BASE = "https://netbird.socrat.alchemmist.xyz/api/"
Doc = dict[str, object]
Docs = list[Doc]


def narrowed(value: object, message: str) -> None:
    """Stop when an already-checked optional value is unexpectedly absent."""
    if value is None:
        raise RuntimeError(message)


def require(ok: object, message: str) -> None:
    """Stop unless the audited invariant holds."""
    if not ok:
        raise ValueError(message)


def as_doc(value: object) -> Doc:
    """Return one JSON object in place, rejecting anything else fail-closed.

    The reconciler mutates the documents it reads, so this validator must never
    copy: a non-string-keyed object is rebuilt once, every other object is
    returned unchanged.
    """
    if not isinstance(value, dict):
        msg = "JSON_OBJECT_REQUIRED"
        raise TypeError(msg)
    if any(not isinstance(key, str) for key in value):
        return {str(key): item for key, item in value.items()}
    return value


def as_docs(value: object) -> Docs:
    """Return the objects of one JSON array, rejecting anything else."""
    if not isinstance(value, list):
        msg = "JSON_ARRAY_REQUIRED"
        raise TypeError(msg)
    for index, item in enumerate(value):
        value[index] = as_doc(item)
    return cast("Docs", value)


def as_list(value: object) -> list[object]:
    """Return one JSON array with its raw entries."""
    if not isinstance(value, list):
        msg = "JSON_ARRAY_REQUIRED"
        raise TypeError(msg)
    return list(value)


def member(document: object, key: str) -> Doc:
    """Return one nested JSON object."""
    return as_doc(as_doc(document)[key])


def members(document: object, key: str) -> Docs:
    """Return the objects of one nested JSON array."""
    return as_docs(as_doc(document)[key])


def opt_member(document: object, key: str) -> Doc:
    """Return one optional nested JSON object, or an empty object."""
    return as_doc(as_doc(document).get(key, {}))


def node_map(document: object, key: str) -> dict[str, Doc]:
    """Return one map of documents in place, rejecting a foreign entry shape.

    Callers record enrollment state through the returned map, so the underlying
    nested dictionary is validated and returned without copying.
    """
    raw = member(document, key)
    for name, value in raw.items():
        if not isinstance(value, dict) or any(not isinstance(inner, str) for inner in value):
            raw[name] = as_doc(value)
    return cast("dict[str, Doc]", raw)


def opt_members(document: object, key: str) -> Docs:
    """Return the objects of one optional nested JSON array."""
    return as_docs(as_doc(document).get(key, []))


def as_str(value: object, label: str = "value") -> str:
    """Return one JSON string, rejecting a missing or foreign type."""
    if not isinstance(value, str):
        msg = f"JSON_STRING_REQUIRED_{label}"
        raise TypeError(msg)
    return value


def as_int(value: object, label: str = "value") -> int:
    """Return one JSON whole number, rejecting a missing or foreign type."""
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"JSON_INT_REQUIRED_{label}"
        raise TypeError(msg)
    return value


def as_bool(value: object, label: str = "value") -> bool:
    """Return one JSON boolean, rejecting a missing or foreign type."""
    if not isinstance(value, bool):
        msg = f"JSON_BOOL_REQUIRED_{label}"
        raise TypeError(msg)
    return value


def as_number(value: object, label: str = "value") -> float:
    """Return one JSON number, rejecting a missing or foreign type."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        msg = f"JSON_NUMBER_REQUIRED_{label}"
        raise TypeError(msg)
    return float(value)


def text(document: object, key: str) -> str:
    """Return one JSON string, rejecting a missing or foreign type."""
    return as_str(as_doc(document)[key], key)


def atomic(path: Path, value: object) -> None:
    """Durably write a JSON value to disk via a temporary file and rename."""
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def validate_config(c: Doc) -> Doc:
    """Enforce the reviewed image pin and other config invariants."""
    require(
        re.fullmatch(r"netbirdio/netbird:0\.82\.0@sha256:[a-f0-9]{64}", str(c["image"])),
        "pinned client required",
    )
    require(isinstance(c["nodes"], dict) and c["nodes"], "inventory nodes required")
    inventory = as_doc(c["nodes"])
    ips = []
    for name, value in inventory.items():
        require(re.fullmatch(r"socrat-[0-9]+", name), "invalid inventory node name")
        require(isinstance(value, str), "inventory address must be a string")
        ip = ipaddress.ip_address(as_str(value, "inventory address"))
        require(
            isinstance(ip, ipaddress.IPv4Address)
            and ip in ipaddress.ip_network("10.250.0.0/24")
            and int(str(ip).split(".")[-1]) not in (0, 255),
            "explicit WG host address required",
        )
        ips.append(str(ip))
    require(len(ips) == len(set(ips)), "duplicate WG addresses")
    require(
        isinstance(c.get("reserved_addresses"), list),
        "reserved client address inventory required",
    )
    reserved = {
        str(ipaddress.ip_address(as_str(v, "reserved address")))
        for v in as_list(c["reserved_addresses"])
    }
    require(not set(ips) & reserved, "node address collides with a human/device WG client")
    require(
        set(as_list(c.get("kernel_only_nodes", []))) <= set(inventory),
        "kernel-only nodes must be admitted inventory nodes",
    )
    return c


def manifests(
    host: str,
    image: str,
    *,
    enrollment: bool = False,
    kernel_only: bool = False,
) -> Docs:
    """Render the node Deployment and Service manifests for a reviewed host.

    In kernel-only mode a fresh Docker entrypoint would start an
    interactive SSO `up` and race the one-off controller enrollment,
    so only the service daemon runs.
    """
    require(re.fullmatch(r"socrat-[0-9]+", host), "invalid node")
    name = "machine-" + host
    labels: Doc = {"app": name}
    env = {
        "NB_MANAGEMENT_URL": BASE[:-5],
        "NB_HOSTNAME": name,
        "NB_INTERFACE_NAME": "nb-host",
        "NB_WIREGUARD_PORT": "51871",
        "NB_DISABLE_CLIENT_ROUTES": "true",
        "NB_DISABLE_SERVER_ROUTES": "false",
        "NB_DISABLE_DNS": "true",
        "NB_DISABLE_IPV6": "true",
        "NB_DISABLE_FIREWALL": "false",
        "NB_ALLOW_SERVER_SSH": "false",
        "NB_CONFIG": "/etc/netbird/config.json",
        "NB_LOG_LEVEL": "warn",
        "NB_LOG_FILE": "/dev/null",
        "NB_ENABLE_CAPTURE": "false",
    }
    container: Doc = {
        "name": "peer",
        "image": image,
        "env": [{"name": k, "value": v} for k, v in env.items()],
        "resources": {
            "requests": {"memory": "32Mi", "cpu": "10m"},
            "limits": {"memory": "96Mi", "cpu": "500m"},
        },
        "securityContext": {
            "runAsUser": 0,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"], "add": ["NET_ADMIN", "NET_RAW", "BPF"]},
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "volumeMounts": [
            {"name": "state", "mountPath": "/etc/netbird"},
            {"name": "tun", "mountPath": "/dev/net/tun"},
        ],
    }
    if kernel_only:
        container["command"] = ["netbird"]
        container["args"] = ["service", "run"]
        container["volumeMounts"] = [
            mount for mount in members(container, "volumeMounts") if mount["name"] != "tun"
        ]
    if enrollment:
        members(container, "env").append(
            {
                "name": "NB_SETUP_KEY",
                "valueFrom": {"secretKeyRef": {"name": name + "-enrollment", "key": "setup-key"}},
            }
        )
    documents: Docs = [
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": name, "namespace": NS},
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "storageClassName": "local-path",
                "resources": {"requests": {"storage": "64Mi"}},
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": name, "namespace": NS},
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": labels},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "hostNetwork": True,
                        "dnsPolicy": "ClusterFirstWithHostNet",
                        "automountServiceAccountToken": False,
                        "nodeSelector": {"kubernetes.io/hostname": host},
                        "tolerations": [
                            {
                                "key": "homelab.io/bootstrap",
                                "operator": "Equal",
                                "value": "true",
                                "effect": "NoSchedule",
                            }
                        ],
                        "containers": [container],
                        "volumes": [
                            {
                                "name": "state",
                                "persistentVolumeClaim": {"claimName": name},
                            },
                            {
                                "name": "tun",
                                "hostPath": {
                                    "path": "/dev/net/tun",
                                    "type": "CharDevice",
                                },
                            },
                        ],
                    },
                },
            },
        },
    ]

    if kernel_only:
        spec = member(member(member(documents[1], "spec"), "template"), "spec")
        spec["volumes"] = [volume for volume in members(spec, "volumes") if volume["name"] != "tun"]
        members(spec, "tolerations").append(
            {
                "key": "homelab.io/no-nfs",
                "operator": "Equal",
                "value": "true",
                "effect": "NoSchedule",
            }
        )
    return documents


def policy_body(source: object, resource: object) -> Doc:
    """Build the admin-to-node policy body for one inventory /32 resource."""
    return {
        "name": f"admin-wg-{resource}",
        "enabled": True,
        "description": "Inventory node /32; native SSH authentication still required",
        "rules": [
            {
                "name": "admin-to-wg-node",
                "enabled": True,
                "action": "accept",
                "protocol": "all",
                "bidirectional": False,
                "sources": [source],
                "destinationResource": {"id": resource, "type": "host"},
            }
        ],
    }


def member_ids(group: object) -> set[object]:
    """Return the ids of every peer currently recorded in the group."""
    return {
        as_doc(peer)["id"] if isinstance(peer, dict) else peer
        for peer in as_list(as_doc(group).get("peers") or [])
    }


def unique(items: object, key: str, value: object) -> Doc:
    """Return the exactly one item matching key=value, refusing ambiguity."""
    found = [doc for doc in as_docs(items) if doc.get(key) == value]
    require(len(found) == 1, "missing or ambiguous " + key)
    return found[0]


def policy_ok(p: object, admin: object, resource: object = None, group: object = None) -> bool:
    """Check that a policy matches the reviewed single-rule admin grant shape."""
    policy = as_doc(p)
    rules = as_docs(policy.get("rules") or [])
    if not as_bool(policy.get("enabled", False), "enabled") or len(rules) != 1:
        return False
    r = as_doc(rules[0])
    src = {entry["id"] for entry in opt_members(r, "sources")}
    dst = {entry["id"] for entry in opt_members(r, "destinations")}
    return bool(
        as_bool(r.get("enabled", False), "enabled")
        and r.get("action") == "accept"
        and r.get("protocol") == "all"
        and r.get("bidirectional") is False
        and not r.get("ports")
        and src == {admin}
        and opt_member(r, "destinationResource").get("id") == resource
        and (resource is None or member(r, "destinationResource")["type"] == "host")
        and dst == ({group} if group else set())
    )


class _PlanInputs(NamedTuple):
    """Guarded policies and inventory-node context for reconcile."""

    policies: Docs | None
    node: Doc | None
    address: str | None
    entry: Doc | None
    seed: Doc | None
    host: str


class _ResourceReview(NamedTuple):
    """Reviewed network resource and its managed admin-policy grants."""

    resources_path: str
    resource: Doc | None
    matching: Docs


def node_ready(node: object) -> bool:
    """Report whether the Kubernetes node currently reports a Ready condition."""
    status = opt_member(node, "status")
    return any(
        condition["type"] == "Ready" and condition["status"] == "True"
        for condition in opt_members(status, "conditions")
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        """Refuse redirects so credentials are never forwarded."""
        return


class Runtime:
    """Runtime wrapper for reconciling NetBird node state."""

    def __init__(self, folder: Path, config: Doc, *, apply: bool = False) -> None:
        """Initialize the reconciliation runtime."""
        self.folder = folder
        self.config: Doc = validate_config(config)
        self.apply = apply
        self.k = [
            "env",
            "K3S_CONFIG_FILE=/dev/null",
            "kubectl",
            "--kubeconfig",
            "/etc/rancher/k3s/k3s.yaml",
        ]
        require(folder.stat().st_uid == os.geteuid(), "state directory owner mismatch")
        self.auth_path = folder / "credential.json"
        require(not self.auth_path.is_symlink(), "credential symlink refused")
        self.auth: Doc = as_doc(json.loads(self.auth_path.read_text()))
        require(not self.auth_path.stat().st_mode & 0o077, "credential permissions")
        self.state_path = folder / "bindings.json"
        require(not self.state_path.is_symlink(), "bindings symlink refused")
        self.state: Doc = (
            as_doc(json.loads(self.state_path.read_text()))
            if self.state_path.exists()
            else {"nodes": {}}
        )
        require(
            not self.state.get("pending"),
            "uncertain previous write: inspect private bindings; no blind replay",
        )
        self.changed = False

    def api(self, method: str, path: str, body: object = None) -> object:
        """Call the NetBird management API with the pinned token."""
        req = urllib.request.Request(
            BASE + path,
            method=method,
            headers={
                "Authorization": f"Token {text(self.auth, 'token')}",
                "Content-Type": "application/json",
            },
            data=None if body is None else json.dumps(body).encode(),
        )
        with urllib.request.build_opener(NoRedirect).open(req, timeout=20) as response:
            blob = response.read()
            return json.loads(blob) if blob else None

    def kub(
        self,
        args: Sequence[str],
        obj: Doc | None = None,
        *,
        optional: bool = False,
        stdin: bytes | None = None,
    ) -> bytes:
        """Run a kubectl command with a strict allowlist per operation."""
        argv = list(args)
        operation = argv[2] if argv[:1] == ["-n"] else argv[0]
        require(
            operation in ("get", "exec", "wait", "rollout", "delete"),
            "Kubernetes deployment mutations are exclusive to Argo CD",
        )
        if operation == "rollout":
            require(
                (argv[2:] if argv[:1] == ["-n"] else argv)[1] == "status",
                "only read-only rollout status is permitted",
            )
        if operation == "delete":
            require(
                argv[:2] == ["delete", "--raw"]
                and argv[2].startswith("/api/v1/namespaces/" + NS + "/pods/")
                and obj is not None
                and obj.get("kind") == "DeleteOptions"
                and member(obj, "preconditions").get("uid")
                and member(obj, "preconditions").get("resourceVersion"),
                "only UID-bound operational pod restart is permitted",
            )
        if optional:
            argv += ["--ignore-not-found"]
        p = subprocess.run(
            self.k + argv,
            input=stdin
            if stdin is not None
            else (None if obj is None else json.dumps(obj).encode()),
            capture_output=True,
            timeout=180,
            check=False,
        )
        require(
            p.returncode == 0,
            "Kubernetes operation failed; inspect locally without dumping secrets",
        )
        return p.stdout

    def get(self, kind: str, name: str, ns: str = NS, *, optional: bool = False) -> Doc | None:
        """Fetch one object if present, or None when missing."""
        out = self.kub(["-n", ns, "get", kind, name, "-o", "json"], optional=optional)
        return as_doc(json.loads(out)) if out.strip() else None

    def save(self) -> None:
        """Persist the reconciler state atomically."""
        atomic(self.state_path, self.state)

    def write(self, method: str, path: str, body: object) -> Doc | None:
        """Apply an already-verified mutation if planning permits it."""
        require(self.apply, "plan attempted mutation")
        require(not self.state.get("pending"), "uncertain previous write")
        self.state["pending"] = {"method": method, "path": path}
        self.save()
        response = self.api(method, path, body)
        del self.state["pending"]
        self.save()
        self.changed = True
        return None if response is None else as_doc(response)

    @staticmethod
    def require_argocd(obj: Doc) -> None:
        """Assert the manifest is owned by the Argo CD application."""
        meta = member(obj, "metadata")
        require(
            str(
                opt_member(meta, "annotations").get("argocd.argoproj.io/tracking-id", "")
            ).startswith("netbird:")
            or opt_member(meta, "labels").get("app.kubernetes.io/instance") == "netbird",
            "workload/PVC must already be owned by the root-managed netbird Argo CD Application",
        )

    def restart_without_key(self, host: str, deployment: Doc) -> None:
        """Restart the deployment pod so the node key is never persisted.

        Operational acceptance restart only: never edit or create a
        workload spec.
        """
        pods = members(
            as_doc(
                json.loads(
                    self.kub(
                        [
                            "-n",
                            NS,
                            "get",
                            "pods",
                            "-l",
                            "app=machine-" + host,
                            "-o",
                            "json",
                        ]
                    )
                )
            ),
            "items",
        )
        require(len(pods) == 1, "ambiguous agent pod; no restart")
        pod = pods[0]
        pod_meta = member(pod, "metadata")
        owners = opt_members(pod_meta, "ownerReferences")
        require(
            len(owners) == 1 and owners[0]["kind"] == "ReplicaSet" and owners[0].get("controller"),
            "unexpected agent pod owner",
        )
        rs = self.get("replicaset", text(owners[0], "name"))
        require(
            rs is not None
            and member(rs, "metadata")["uid"] == owners[0]["uid"]
            and any(
                owner["kind"] == "Deployment"
                and owner["uid"] == member(deployment, "metadata")["uid"]
                and owner.get("controller")
                for owner in opt_members(member(rs, "metadata"), "ownerReferences")
            ),
            "pod/deployment UID binding changed",
        )
        self.kub(
            [
                "delete",
                "--raw",
                "/api/v1/namespaces/" + NS + "/pods/" + text(pod_meta, "name"),
                "-f",
                "-",
            ],
            {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {
                    "uid": pod_meta["uid"],
                    "resourceVersion": pod_meta["resourceVersion"],
                },
            },
        )
        self.kub(
            [
                "-n",
                NS,
                "wait",
                "--for=delete",
                "pod/" + text(pod_meta, "name"),
                "--timeout=90s",
            ]
        )
        self.kub(
            [
                "-n",
                NS,
                "rollout",
                "status",
                "deployment/machine-" + host,
                "--timeout=120s",
            ]
        )
        self.kub(
            [
                "-n",
                NS,
                "exec",
                "deployment/machine-" + host,
                "--",
                "sh",
                "-c",
                "timeout 45 netbird status --check ready",
            ]
        )

    def enroll_argocd_agent(
        self, host: str, node: Doc, deployment: Doc, pvc: Doc
    ) -> tuple[Doc, Doc] | None:
        """Enroll the node and record ownership before any restart.

        The setup key is passed over the authenticated exec stdin
        stream, never argv, env, Git or a Secret: v0.82 reads
        --setup-key-file using os.ReadFile, so /dev/stdin works.
        """
        self.require_argocd(deployment)
        self.require_argocd(pvc)
        peers = as_docs(self.api("GET", "peers"))
        require(
            not any(
                peer.get("hostname") == host or peer.get("name") == "machine-" + host
                for peer in peers
            ),
            "orphan existing peer: no name adoption",
        )
        raw = as_doc(
            json.loads(
                self.kub(
                    [
                        "-n",
                        NS,
                        "exec",
                        "deployment/machine-" + host,
                        "--",
                        "netbird",
                        "status",
                        "--json",
                    ]
                )
            )
        )
        require(
            raw.get("daemonStatus") == "NeedsLogin" and not raw.get("netbirdIp"),
            "only a fresh unregistered Argo CD agent can be enrolled; never reset an identity",
        )
        if not self.apply:
            return None
        state_nodes = node_map(self.state, "nodes")
        state_nodes[host] = {
            "phase": "enrolling",
            "node_uid": member(node, "metadata")["uid"],
            "address": as_str(member(self.config, "nodes")[host], "inventory address"),
            "deployment_uid": member(deployment, "metadata")["uid"],
            "pvc_uid": member(pvc, "metadata")["uid"],
        }
        self.save()
        key = self.write(
            "POST",
            "setup-keys",
            {
                "name": "inventory-" + host,
                "type": "one-off",
                "expires_in": 600,
                "usage_limit": 1,
                "auto_groups": [],
                "ephemeral": False,
                "allow_extra_dns_labels": False,
            },
        )
        key = as_doc(key)
        state_nodes[host]["setup_key_id"] = key["id"]
        self.save()
        try:
            self.kub(
                [
                    "-n",
                    NS,
                    "exec",
                    "-i",
                    "deployment/machine-" + host,
                    "--",
                    "netbird",
                    "up",
                    "--setup-key-file",
                    "/dev/stdin",
                ],
                stdin=text(key, "key").encode(),
            )
            self.kub(
                [
                    "-n",
                    NS,
                    "exec",
                    "deployment/machine-" + host,
                    "--",
                    "sh",
                    "-c",
                    "timeout 45 netbird status --check ready",
                ]
            )
            peer, status = self.peer_for_status(host)
        finally:
            self.state["cleanup"] = {
                "setup_key_id": key["id"],
                "node": host,
                "revoked": False,
            }
            self.save()
            retired = as_doc(
                self.api(
                    "PUT",
                    "setup-keys/" + text(key, "id"),
                    {"revoked": True, "auto_groups": []},
                )
            )
            require(retired["revoked"], "setup-key retirement failed")
            member(self.state, "cleanup")["revoked"] = True
            self.save()
        self.restart_without_key(host, deployment)
        again, second = self.peer_for_status(host)
        require(
            peer["id"] == again["id"] and status == second,
            "identity changed on key-free restart",
        )
        for kind, original in (("deployment", deployment), ("pvc", pvc)):
            current = self.get(kind, "machine-" + host)
            require(
                current is not None
                and member(current, "metadata")["uid"] == member(original, "metadata")["uid"],
                "Argo CD workload or storage replaced during enrollment",
            )
        return peer, status

    def guard(self) -> Docs:
        """Validate the Argo CD application and inventory configuration."""
        app = as_doc(self.get("application", "netbird", ns="argocd"))
        app_spec = member(app, "spec")
        source = opt_member(app_spec, "source")
        require(
            app_spec["project"] == "default"
            and source.get("path") == "charts/netbird"
            and source.get("targetRevision") == "main"
            and source.get("repoURL") == "https://github.com/alchemmist/homelab.git"
            and (
                str(
                    opt_member(member(app, "metadata"), "annotations").get(
                        "argocd.argoproj.io/tracking-id", ""
                    )
                ).startswith("root:")
                or opt_member(member(app, "metadata"), "labels").get("app.kubernetes.io/instance")
                == "root"
            ),
            "root-managed GitOps Application required; do not create one manually",
        )
        groups = as_docs(self.api("GET", "groups"))
        self.admin = unique(groups, "name", ADMIN)
        self.group = unique(groups, "name", DEST)
        require(
            self.admin["issued"] == "jwt" and not self.admin.get("resources"),
            "real JWT admin source required",
        )
        require(
            self.group["issued"] == "api" and not self.group.get("resources"),
            "dedicated machine destinations required",
        )
        net = unique(self.api("GET", "networks"), "name", NETWORK)
        self.network = text(net, "id")
        routers = as_docs(self.api("GET", "networks/" + self.network + "/routers"))
        require(
            len(routers) == 1
            and not routers[0].get("peer")
            and as_list(routers[0]["peer_groups"]) == [text(self.group, "id")]
            and routers[0]["enabled"]
            and routers[0]["masquerade"]
            and routers[0]["metric"] == ROUTER_METRIC,
            "native group-router drift",
        )
        cluster = member(as_doc(self.get("namespace", "kube-system", ns="default")), "metadata")[
            "uid"
        ]
        namespace = member(as_doc(self.get("namespace", NS, ns="default")), "metadata")["uid"]
        binding = {
            "cluster_uid": cluster,
            "namespace_uid": namespace,
            "network_id": self.network,
            "router_id": routers[0]["id"],
            "admin_id": self.admin["id"],
            "group_id": self.group["id"],
        }
        require(
            self.state.get("scope", binding) == binding,
            "cluster/account/scope binding changed",
        )
        self.state["scope"] = binding
        policies = as_docs(self.api("GET", "policies"))
        all_id = unique(groups, "name", "All")["id"]
        for policy in policies:
            for rule in opt_members(policy, "rules"):
                if policy.get("enabled") and rule.get("enabled") and rule.get("action") == "accept":
                    endpoints = opt_members(rule, "sources") + opt_members(rule, "destinations")
                    require(
                        all_id not in {endpoint["id"] for endpoint in endpoints},
                        "All-device grant violates enrollment default deny",
                    )
        require(
            any(policy_ok(p, self.admin["id"], group=self.group["id"]) for p in policies),
            "admin own-node INPUT policy missing or broadened",
        )
        return policies

    def status(self, host: str) -> Doc:
        """Read the current enrollment status of the host's node."""
        value = as_doc(
            json.loads(
                self.kub(
                    [
                        "-n",
                        NS,
                        "exec",
                        "deployment/machine-" + host,
                        "--",
                        "netbird",
                        "status",
                        "--json",
                    ]
                )
            )
        )
        require(value["daemonStatus"] == "Connected", "agent not connected")
        return {
            "ip": str(ipaddress.ip_interface(text(value, "netbirdIp")).ip),
            "key": value["publicKey"],
        }

    def peer_for_status(self, host: str) -> tuple[Doc, Doc]:
        """Return the peer record matching the host's enrolled IP."""
        status = self.status(host)
        p = unique(self.api("GET", "peers"), "ip", status["ip"])
        require(
            p["connected"]
            and not p["user_id"]
            and not p["approval_required"]
            and not p["login_expired"]
            and bool(p["hostname"])
            and p["name"] == "machine-" + host,
            "machine peer identity/admission mismatch",
        )
        return p, status

    def verify_deployment(self, host: str, d: Doc) -> None:
        """Verify the deployment manifest matches the expected rendering."""
        expected = manifests(
            host,
            str(self.config["image"]),
            kernel_only=host in as_list(self.config.get("kernel_only_nodes", [])),
        )[1]
        spec = member(member(member(d, "spec"), "template"), "spec")
        want = member(member(member(expected, "spec"), "template"), "spec")
        containers = as_docs(spec["containers"])
        wanted_containers = as_docs(want["containers"])
        require(
            member(d, "spec")["replicas"] == 1
            and member(spec, "nodeSelector") == member(want, "nodeSelector")
            and as_bool(spec["hostNetwork"], "hostNetwork")
            and spec["automountServiceAccountToken"] is False
            and len(containers) == 1,
            "agent placement/config drift",
        )
        c, wc = as_doc(containers[0]), as_doc(wanted_containers[0])
        require(
            c["image"] == wc["image"]
            and c["env"] == wc["env"]
            and c["volumeMounts"] == wc["volumeMounts"]
            and c["securityContext"] == wc["securityContext"],
            "agent image/env/security drift",
        )
        require(spec["volumes"] == want["volumes"], "persistent identity volumes drift")

    def _plan_inputs(self, host: str, seed: Doc | None) -> _PlanInputs:
        """Review adoption bindings and collect the inventory-node context."""
        inventory = {
            key: as_str(value, "inventory address")
            for key, value in member(self.config, "nodes").items()
        }
        require(host in inventory, "host not enabled in inventory")
        policies = self.guard()
        state_nodes = node_map(self.state, "nodes")
        known = {doc["peer_id"] for doc in state_nodes.values() if doc.get("peer_id")}
        seed_nodes = opt_member(seed, "nodes") if seed else {}
        known |= {as_doc(value)["id"] for value in seed_nodes.values() if isinstance(value, dict)}
        require(
            member_ids(self.group) <= known,
            "unbound machine-group member: explicit initial adoption required",
        )
        node = self.get("node", host, ns="default", optional=True)
        if node is None or not node_ready(node):
            return _PlanInputs(
                policies=None, node=None, address=None, entry=None, seed=seed, host=host
            )
        return _PlanInputs(
            policies=policies,
            node=node,
            address=inventory[host],
            entry=state_nodes.get(host),
            seed=seed,
            host=host,
        )

    def _verify_ready_entry(self, inputs: _PlanInputs) -> None:
        """Require a previously enrolled node to keep its recorded identity."""
        entry = inputs.entry
        if not entry:
            return
        node = inputs.node
        if node is None:
            failure = "node record required"
            raise RuntimeError(failure)
        metadata = member(node, "metadata")
        require(
            entry["phase"] == "ready",
            "incomplete enrollment: inspect private state, never reissue automatically",
        )
        require(
            entry["node_uid"] == metadata["uid"] and entry["address"] == inputs.address,
            "node reinstallation/address change requires explicit retirement",
        )

    def _existing_peer(self, inputs: _PlanInputs, d: Doc, pvc: Doc) -> tuple[Doc, Doc] | None:
        """Verify existing identity storage and locate or enroll its agent peer."""
        host = inputs.host
        self.require_argocd(d)
        self.require_argocd(pvc)
        self.verify_deployment(host, d)
        seed_nodes = opt_member(inputs.seed, "nodes") if inputs.seed else {}
        if inputs.entry or seed_nodes.get(host):
            p, status = self.peer_for_status(host)
            if not inputs.entry:
                require(
                    member(seed_nodes, host)["id"] == p["id"],
                    "trusted migration binding mismatch",
                )
            return p, status
        node = inputs.node
        if node is None:
            failure = "node record required"
            raise RuntimeError(failure)
        return self.enroll_argocd_agent(host, node, d, pvc)

    def _require_lost_storage_absent(self, inputs: _PlanInputs) -> None:
        """Refuse re-enrollment when identity storage was lost."""
        seed_nodes = opt_member(inputs.seed, "nodes") if inputs.seed else {}
        require(
            inputs.entry is None and not seed_nodes.get(inputs.host),
            "lost identity storage: no re-enrollment",
        )
        host = inputs.host
        require(
            not any(
                peer.get("hostname") == host or peer.get("name") == "machine-" + host
                for peer in as_docs(self.api("GET", "peers"))
            ),
            "orphan existing peer: no name adoption",
        )

    def _binding(self, inputs: _PlanInputs, d: Doc, pvc: Doc, p: Doc, status: Doc) -> Doc:
        """Assemble the persistent node/peer identity binding."""
        if inputs.node is None:
            msg = "node required to build a peer binding"
            raise ValueError(msg)
        return {
            "phase": "ready",
            "node_uid": member(inputs.node, "metadata")["uid"],
            "address": inputs.address,
            "deployment_uid": member(d, "metadata")["uid"],
            "pvc_uid": member(pvc, "metadata")["uid"],
            "peer_id": p["id"],
            "ip": status["ip"],
            "public_key": status["key"],
        }

    def _require_bound_identity(self, inputs: _PlanInputs, binding: Doc, p: Doc) -> None:
        """Require recorded bindings and destination-group membership to hold."""
        require(
            inputs.entry is None or inputs.entry == binding,
            "persistent node/peer identity drift",
        )
        require(
            inputs.entry is None or p["id"] in member_ids(self.group),
            "bound node removed from destination group; no automatic regrant",
        )

    def _require_local_address(self, host: str, address: str) -> None:
        """Require the inventory WG address to exist on the actual node."""
        local = as_docs(
            json.loads(
                self.kub(
                    [
                        "-n",
                        NS,
                        "exec",
                        "deployment/machine-" + host,
                        "--",
                        "ip",
                        "-j",
                        "address",
                        "show",
                        "dev",
                        "wg-socrat",
                    ]
                )
            )
        )
        require(
            any(
                item.get("local") == address
                for entry in local
                for item in opt_members(entry, "addr_info")
            ),
            "inventory WG address is not on the actual node",
        )

    def _verify_mesh_ping(self, host: str, peer: Doc) -> None:
        """Ping every Ready inventory node when this peer is not yet admitted.

        Only Ready targets are required, so an offline node is not
        mistaken for a broken mesh.
        """
        nodes = members(json.loads(self.kub(["get", "nodes", "-o", "json"])), "items")
        ready = {
            as_str(member(node, "metadata")["name"], "node name")
            for node in nodes
            if any(
                condition["type"] == "Ready" and condition["status"] == "True"
                for condition in members(member(node, "status"), "conditions")
            )
        }
        if peer["id"] not in member_ids(self.group):
            inventory = member(self.config, "nodes")
            for h in sorted(ready & inventory.keys()):
                self.kub(
                    [
                        "-n",
                        NS,
                        "exec",
                        "deployment/machine-" + host,
                        "--",
                        "ping",
                        "-n",
                        "-c",
                        "1",
                        "-W",
                        "3",
                        as_str(inventory[h], "inventory address"),
                    ]
                )

    def _reviewed_resource(self, host: str, address: str) -> tuple[str, Doc | None]:
        """Locate the existing reviewed /32 resource for this inventory address."""
        resources_path = "networks/" + self.network + "/resources"
        found = [
            resource
            for resource in as_docs(self.api("GET", resources_path))
            if resource["address"] == address + "/32"
        ]
        require(len(found) <= 1, "duplicate WG host resources")
        resource = found[0] if found else None
        if resource:
            require(
                resource["name"] == "wg-" + host
                and resource["enabled"]
                and resource["type"] == "host"
                and not resource.get("groups"),
                "existing resource scope drift",
            )
        return resources_path, resource

    def _matching_policies(self, policies: Docs, resource: Doc | None) -> Docs:
        """Collect and verify the managed admin-policy grant for the resource."""
        if not resource:
            return []
        matching = [
            policy
            for policy in policies
            if any(
                opt_member(rule, "destinationResource").get("id") == resource["id"]
                for rule in members(policy, "rules")
            )
            and as_str(policy["name"], "policy name").startswith("admin-wg-")
        ]
        require(len(matching) <= 1, "duplicate managed resource policies")
        if matching:
            require(
                policy_ok(matching[0], self.admin["id"], resource=resource["id"]),
                "admin resource policy drift",
            )
        return matching

    def _resource_review(self, inputs: _PlanInputs) -> _ResourceReview:
        """Assemble the reviewed network resource and its managed admin policy."""
        address = inputs.address
        policies = inputs.policies
        if address is None:
            failure = "inventory address required for resources"
            raise RuntimeError(failure)
        if policies is None:
            failure = "policy state required for resources"
            raise RuntimeError(failure)
        resources_path, resource = self._reviewed_resource(inputs.host, address)
        matching = self._matching_policies(policies, resource)
        return _ResourceReview(resources_path=resources_path, resource=resource, matching=matching)

    def _require_grant_aligned(
        self, grant: Doc | None, inputs: _PlanInputs, peer: Doc, review: _ResourceReview
    ) -> None:
        """Require managed grants to be present without silent replacement or loss."""
        if grant:
            require(
                review.resource is not None
                and review.resource["id"] == grant["resource_id"]
                and review.matching
                and review.matching[0]["id"] == grant["policy_id"],
                "managed grant removed/replaced: explicit review required, no resurrection",
            )
        elif inputs.entry:
            seed_nodes = opt_member(inputs.seed, "nodes") if inputs.seed else {}
            legacy = seed_nodes.get(inputs.host)
            require(
                isinstance(legacy, dict)
                and as_doc(legacy).get("id") == peer["id"]
                and review.resource is not None
                and bool(review.matching),
                "legacy binding needs explicit grant-ID migration",
            )

    def _apply_admission(
        self,
        inputs: _PlanInputs,
        binding: Doc,
        grant: Doc | None,
        peer: Doc,
        review: _ResourceReview,
    ) -> _ResourceReview:
        """Apply phase one: record admission and join the destination group."""
        state_nodes = node_map(self.state, "nodes")
        state_nodes[inputs.host] = {**binding, "phase": "admitting"}
        self.save()
        if inputs.entry is None or grant is None:
            self.changed = True
        group_id = as_str(self.group["id"], "machine group id")
        if peer["id"] not in member_ids(self.group):
            fresh = as_doc(self.api("GET", "groups/" + group_id))
            require(
                member_ids(fresh) == member_ids(self.group)
                and not fresh.get("resources")
                and fresh.get("issued") == "api"
                and fresh.get("name") == DEST,
                "concurrent machine-group change",
            )
            self.write(
                "PUT",
                "groups/" + group_id,
                {
                    "name": DEST,
                    "resources": [],
                    "peers": sorted(
                        as_str(member_id, "peer id")
                        for member_id in member_ids(self.group) | {peer["id"]}
                    ),
                },
            )
        if review.resource is None:
            address = inputs.address
            if address is None:
                failure = "inventory address required for resource"
                raise RuntimeError(failure)
            created = self.write(
                "POST",
                review.resources_path,
                {
                    "name": "wg-" + inputs.host,
                    "description": "Inventory WG node; no broader prefix",
                    "address": address + "/32",
                    "enabled": True,
                },
            )
            if created is None:
                failure = "resource creation returned no record"
                raise RuntimeError(failure)
            return review._replace(resource=created)
        return review

    def _apply_grant(self, inputs: _PlanInputs, binding: Doc, review: _ResourceReview) -> None:
        """Apply phase two: ensure the admin policy grant and persist final bindings."""
        matching = review.matching
        resource = review.resource
        if resource is None:
            failure = "reviewed resource missing at grant phase"
            raise RuntimeError(failure)
        if not matching:
            created = self.write(
                "POST",
                "policies",
                policy_body(self.admin["id"], resource["id"]),
            )
            if created is None:
                failure = "policy creation returned no record"
                raise RuntimeError(failure)
            matching = [created]
        grants = node_map(self.state, "grants") if "grants" in self.state else {}
        self.state["grants"] = grants
        grants[inputs.host] = {
            "resource_id": resource["id"],
            "policy_id": matching[0]["id"],
        }
        member(self.state, "nodes")[inputs.host] = binding
        self.save()

    def reconcile(self, host: str, seed: Doc | None = None) -> Doc:
        """Reconcile one host end-to-end through verification and reporting."""
        inputs = self._plan_inputs(host, seed)
        if inputs.node is None:
            return {"changed": False, "status": "deferred-node-not-ready", "node": host}
        self._verify_ready_entry(inputs)
        d = self.get("deployment", "machine-" + host, optional=True)
        pvc = self.get("pvc", "machine-" + host, optional=True)
        if d or pvc:
            require(
                d is not None and pvc is not None,
                "partial/missing identity storage: refuse replacement",
            )
            if d is None:
                failure = "deployment record required"
                raise RuntimeError(failure)
            if pvc is None:
                failure = "pvc record required"
                raise RuntimeError(failure)
            existing = self._existing_peer(inputs, d, pvc)
            if existing is None:
                return {
                    "changed": False,
                    "status": "would-enroll-and-authorize",
                    "node": host,
                }
            p, status = existing
        else:
            self._require_lost_storage_absent(inputs)
            return {
                "changed": False,
                "status": "awaiting-argocd-workloads",
                "node": host,
            }
        binding = self._binding(inputs, d, pvc, p, status)
        self._require_bound_identity(inputs, binding, p)
        address = inputs.address
        if address is None:
            failure = "inventory address required for a ready node"
            raise RuntimeError(failure)
        self._require_local_address(inputs.host, address)
        self._verify_mesh_ping(inputs.host, p)
        review = self._resource_review(inputs)
        grant = node_map(self.state, "grants").get(host) if "grants" in self.state else None
        self._require_grant_aligned(grant, inputs, p, review)
        if self.apply:
            review = self._apply_admission(inputs, binding, grant, p, review)
            self._apply_grant(inputs, binding, review)
        return {
            "changed": self.changed,
            "status": "ready" if self.apply else "validated-plan",
            "node": host,
        }


def main() -> None:
    """Verify the pinning config and reconcile the reviewed node state."""
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--node")
    parser.add_argument("--adopt-state", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    folder = args.state_dir
    require(
        folder.is_dir() and not folder.is_symlink() and not folder.stat().st_mode & 0o077,
        "private state directory required",
    )
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        c = json.loads(args.config.read_text())
        runtime = Runtime(folder, c, apply=args.apply)
        seed = json.loads(args.adopt_state.read_text()) if args.adopt_state else None
        require(args.node is not None, "explicit selected inventory node required")
        print(json.dumps(runtime.reconcile(args.node, seed)))


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ) as e:
        print(
            json.dumps(
                {
                    "status": "blocked",
                    "error_type": type(e).__name__,
                    "reason": str(e)
                    if isinstance(e, ValueError)
                    else "inspect private state; output intentionally redacted",
                }
            )
        )
        sys.exit(1)
