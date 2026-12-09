#!/usr/bin/env python3
"""Offline-only NetBird pilot compiler. Never applies resources or calls production APIs.

A Document is a decoded input document or rendered Kubernetes object. The pilot
only ever reads inputs and builds outputs; nothing here mutates a document in
place. ROOT anchors the locked inputs (deploy/netbird/images.lock.json) but no
rendered artifacts: every command writes its manifests into a fresh --out
directory outside the Git worktree.

The review-gate sets below shrink as the apply grows: REVIEWS is the full
router-aware publication schema, CONTROL_REVIEWS drops router placement and the
endpoint allowlist because a control-plane-only apply does not need them, and
INTERNAL_REVIEWS keeps only what the first apply consumes since it publishes no
DNS, STUN, or Ingress. The remaining module constants are reviewed bounds used
by the compiler's validation rules. GRPC_PREFIXES name the v0.82.0 combined
handler's native gRPC (HTTP/2) services; clients also use exact WebSocket paths.
DENY_PREFIXES keep setup, public invite acceptance, and local authentication
blocked at the edge — the exact authenticated GET invite list is dashboard
metadata, not signup.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard, cast

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

import yaml

Document = dict[str, object]
ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "deploy/netbird/images.lock.json"
REVIEWS = {
    "dns_tls_public_before_vpn",
    "stun_udp_3478_to_nodeport",
    "overlay_overlap_checked",
    "dedicated_router_hosts_confirmed",
    "both_routers_reach_every_resource",
    "endpoint_ip_port_scope_reviewed",
    "ingress_scope_reviewed",
    "storage_locality_reviewed",
    "management_node_reviewed",
    "existing_node_router_mode_reviewed",
    "authentik_groups_claim_verified",
}
CONTROL_REVIEWS = {
    "dns_tls_public_before_vpn",
    "stun_udp_3478_to_nodeport",
    "ingress_scope_reviewed",
    "storage_locality_reviewed",
    "management_node_reviewed",
}
INTERNAL_REVIEWS = {"storage_locality_reviewed", "management_node_reviewed"}
NS = "netbird-pilot"
EDGE = "netbird-edge"
FQDN_MAX_LENGTH = 254
STUN_NODE_PORT_MIN = 30000
STUN_NODE_PORT_MAX = 32767
OVERLAY_MIN_PREFIX = 16
OVERLAY_MAX_PREFIX = 24
ROUTER_METRIC_MAX = 9999
RESOURCE_HOST_PREFIX = 32
FORWARDER_HOST_PREFIX = 32
MAX_TCP_PORT = 65535
PORT_FORWARD_SOURCES_MAX = 8
SECRET_BYTE_LENGTH = 32
DISTINCT_SECRET_COUNT = 3
IPV4 = 4
GRPC_PREFIXES = ("/management.ManagementService/", "/signalexchange.SignalExchange/")
DENY_PREFIXES = (
    "/api/setup",
    "/api/users/invites",
    "/oauth2/auth/local",
    "/oauth2/register",
    "/oauth2/signup",
)
STUN_PORT = 3478
HEALTH_PORT = 9000


def require(ok: object, message: str) -> None:
    """Raise ValueError when ok is false, keeping message as the full detail."""
    if not ok:
        raise ValueError(message)


def text(value: object) -> TypeGuard[str]:
    """Return whether value is a non-blank string."""
    return isinstance(value, str) and bool(value.strip())


def hostname(value: object) -> bool:
    """Return whether value is an approved public FQDN candidate."""
    return (
        text(value)
        and len(value) < FQDN_MAX_LENGTH
        and "." in value
        and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in value.split("."))
        and not value.endswith((".example", ".invalid"))
    )


def identifier(value: object) -> bool:
    """Return whether value is a reviewed Kubernetes identifier candidate."""
    return text(value) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", value) is not None


def existing_node_host(value: object) -> bool:
    """Return whether value names an existing socrat node, not placement approval."""
    if not text(value):
        return False
    if re.fullmatch(r"socrat-[0-3]", value):
        return True
    labels = value.split(".")
    if any(re.fullmatch(r"socrat-[0-3]", label) for label in labels):
        return True
    return len(labels) > 1 and labels[0] in {"0", "1", "2", "3"} and labels[1] == "socrat"


def validate(c: object) -> Document:
    """Validate the full pilot inputs document against the compiler schema.

    The overlay CIDR is bounded to IPv4 by the require() guard before use;
    ipaddress.ip_network() itself returns either family, and require() is opaque to
    mypy so the guard cannot narrow that union — subnet_of() needs a concrete
    IPv4 receiver, hence the casts below.
    """
    expected = {
        "schema_version",
        "management_fqdn",
        "management_node",
        "tls_secret_name",
        "ingress_class",
        "stun_node_port",
        "storage_class",
        "overlay_cidr",
        "authentik_issuer",
        "oidc_client_id",
        "login_group",
        "routing_peers",
        "resources",
        "review",
    }
    require(isinstance(c, dict) and set(c) == expected, "unexpected/missing input keys")
    doc = cast("Document", c)
    require(
        type(doc["schema_version"]) is int and doc["schema_version"] == 1,
        "unsupported schema_version",
    )
    require(hostname(doc["management_fqdn"]), "management_fqdn: approved public FQDN required")
    for key in ["management_node", "tls_secret_name", "storage_class", "ingress_class"]:
        require(identifier(doc[key]), key + ": reviewed Kubernetes identifier required")
    require(
        type(doc["stun_node_port"]) is int
        and STUN_NODE_PORT_MIN <= doc["stun_node_port"] <= STUN_NODE_PORT_MAX,
        "stun_node_port: reviewed free UDP NodePort required",
    )
    overlay = ipaddress.ip_network(cast("str", doc["overlay_cidr"]), strict=True)
    require(
        overlay.version == IPV4 and OVERLAY_MIN_PREFIX <= overlay.prefixlen <= OVERLAY_MAX_PREFIX,
        "overlay_cidr: dedicated IPv4 /16 through /24 required",
    )
    overlay_network = cast("ipaddress.IPv4Network", overlay)
    for protected in [
        "10.250.0.0/24",
        "10.42.0.0/16",
        "10.43.0.0/16",
        "192.168.0.0/24",
        "172.17.0.0/16",
        "172.18.0.0/16",
    ]:
        require(
            not overlay.overlaps(ipaddress.ip_network(protected)),
            "overlay overlaps existing transport",
        )
    require(
        any(
            overlay_network.subnet_of(cast("ipaddress.IPv4Network", ipaddress.ip_network(x)))
            for x in ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"]
        ),
        "overlay must use RFC1918 or CGNAT address space",
    )
    issuer = doc["authentik_issuer"]
    require(
        text(issuer) and re.fullmatch(r"https://[a-z0-9.-]+/application/o/[a-z0-9-]+/", issuer),
        "authentik_issuer: exact HTTPS application issuer required",
    )
    require(text(doc["oidc_client_id"]), "oidc_client_id required (not a secret)")
    require(
        text(doc["login_group"]) and doc["login_group"] != "All",
        "dedicated login_group required",
    )
    require(
        isinstance(doc["review"], dict) and set(doc["review"]) == REVIEWS,
        "review gates must match the compiler schema",
    )
    review = cast("Document", doc["review"])
    for key, value in review.items():
        if key == "existing_node_router_mode_reviewed":
            require(type(value) is bool, "existing-node router review must be explicit")
            continue
        require(value is True, "review gate must explicitly be true: " + key)
    peers = doc["routing_peers"]
    require(
        isinstance(peers, list) and len(peers) == 1,
        "exactly one SSH routing peer; a second peer would claim route HA",
    )
    peer_list = cast("list[Document]", peers)
    for p in peer_list:
        require(
            set(p) == {"name", "host", "failure_domain", "metric"},
            "routing peer keys invalid",
        )
        require(identifier(p["name"]), "routing peer name required")
        require(
            hostname(p["host"])
            or re.fullmatch(r"socrat-[0-3]", cast("str", p["host"])) is not None,
            "routing peer host required",
        )
        if existing_node_host(p["host"]):
            require(
                review["existing_node_router_mode_reviewed"] is True,
                "existing-node router mode requires explicit review",
            )
        require(text(p["failure_domain"]), "routing peer failure_domain required")
        require(
            type(p["metric"]) is int and 1 <= p["metric"] <= ROUTER_METRIC_MAX,
            "router metric invalid",
        )
    declared_resources = doc["resources"]
    require(
        isinstance(declared_resources, list) and bool(declared_resources),
        "explicit resource allowlist required",
    )
    resource_list = cast("list[Document]", declared_resources)
    require(
        len({r["name"] for r in resource_list}) == len(resource_list),
        "duplicate resource names",
    )
    seen: set[tuple[object, tuple[int, ...]]] = set()
    for r in resource_list:
        require(
            set(r) == {"name", "kind", "address", "ports", "source_group", "dns_name"},
            "resource keys invalid",
        )
        require(identifier(r["name"]), "resource name invalid")
        ip = ipaddress.ip_network(cast("str", r["address"]), strict=True)
        require(
            ip.version == IPV4
            and ip.prefixlen == RESOURCE_HOST_PREFIX
            and any(
                cast("ipaddress.IPv4Network", ip).subnet_of(
                    cast("ipaddress.IPv4Network", ipaddress.ip_network(x))
                )
                for x in ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
            )
            and not ip.overlaps(overlay),
            "resources must be RFC1918 IPv4 /32 hosts outside overlay",
        )
        require(
            not any(ip.overlaps(ipaddress.ip_network(x)) for x in ["10.42.0.0/16", "10.43.0.0/16"]),
            "pod/service CIDRs are not pilot endpoints",
        )
        require(r["kind"] in ["web", "ssh"], "only web/ssh resources allowed")
        require(
            isinstance(r["ports"], list)
            and r["ports"]
            and all(type(p) is int and 1 <= p <= MAX_TCP_PORT for p in r["ports"])
            and len(set(r["ports"])) == len(r["ports"]),
            "explicit unique TCP ports required",
        )
        require(
            r["kind"] != "ssh" or r["ports"] == [2222],
            "existing SSH must stay TCP 2222",
        )
        require(
            r["kind"] != "web" or r["ports"] == [443],
            "web pilot permits TLS TCP 443 only",
        )
        require(
            text(r["source_group"]) and r["source_group"] != "All",
            "dedicated source_group required",
        )
        require(
            r["kind"] != "web" or hostname(r["dns_name"]),
            "web dns_name required for TLS/SNI",
        )
        require(
            r["kind"] != "ssh" or r["dns_name"] is None or hostname(r["dns_name"]),
            "SSH DNS invalid",
        )
        ports = cast("list[int]", r["ports"])
        require((r["address"], tuple(ports)) not in seen, "duplicate IP/port resource")
        seen.add((r["address"], tuple(ports)))
    return doc


def image(name: str) -> str:
    """Return the locked image reference for one named image."""
    item = json.loads(LOCK.read_text())["images"][name]

    def field(key: str) -> str:
        """Read a required non-empty image lock field."""
        value: object = item[key]
        if not text(value):
            msg = f"Invalid image {key} for {name}"
            raise ValueError(msg)
        return value

    if item.get("reference"):
        return field("reference")
    return field("repository") + ":" + field("tag") + "@" + field("digest")


def witness_ready(path: Path) -> None:
    """Require a witness file proving an external connector exists."""
    data = json.loads(path.read_text())
    require(
        set(data) == {"external_connectors"},
        "witness must contain only external_connectors",
    )
    require(
        type(data["external_connectors"]) is int and data["external_connectors"] >= 1,
        "external IdP connector required before local authentication can be disabled",
    )


def server_config(c: Document, secrets: dict[str, str], auth_mode: str = "bootstrap") -> Document:
    """Build the runtime config for the v0.82.0 combined server.

    Simplified YAML only exposes `server`. Management.DisableDefaultPolicy is not
    loaded from this file (the management section is internal), so a new account
    still receives the upstream Default allow-all policy until an operator deletes it.
    auth.owner is intentionally absent: that field is stored as a bcrypt hash, not a
    password, and a configured local owner would remain a password login.
    localAuthDisabled cannot be true on the first boot: embedded Dex refuses to start
    unless a non-local connector already exists. The authStore file is a relative
    path because buildEmbeddedIdPConfig joins it to dataDir.
    """
    require(auth_mode in ("bootstrap", "idp-only"), "auth mode invalid")
    management_host = c["management_fqdn"]
    if not text(management_host):
        msg = "management_fqdn must be a non-empty string"
        raise ValueError(msg)
    config = {
        "server": {
            "listenAddress": ":80",
            "exposedAddress": "https://" + management_host + ":443",
            "stunPorts": [STUN_PORT],
            "metricsPort": 9090,
            "healthcheckAddress": ":9000",
            "logLevel": "info",
            "logFile": "console",
            "dataDir": "/var/lib/netbird",
            "disableAnonymousMetrics": True,
            "disableGeoliteUpdate": True,
            "authSecret": secrets["NB_RELAY_SECRET"],
            "auth": {
                "issuer": "https://" + management_host + "/oauth2",
                "localAuthDisabled": auth_mode == "idp-only",
                "signKeyRefreshEnabled": True,
                "sessionCookieEncryptionKey": secrets["NB_COOKIE_KEY"],
                "dashboardRedirectURIs": [
                    "https://" + management_host + x for x in ["/nb-auth", "/nb-silent-auth"]
                ],
                "cliRedirectURIs": ["http://localhost:53000/"],
            },
            "store": {"engine": "sqlite", "encryptionKey": secrets["NB_STORE_KEY"]},
            "authStore": {"engine": "sqlite3", "file": "idp.db"},
        }
    }
    server = config["server"]
    require(
        "owner" not in cast("Document", server["auth"]),
        "local owner credentials are not part of runtime config",
    )
    return cast("Document", config)


def account_settings(c: Document) -> Document:
    """Return the pilot account settings merge document."""
    review = cast("Document", c["review"])
    require(
        review.get("authentik_groups_claim_verified") is True,
        "Authentik groups claim is not verified",
    )
    return {
        "network_range": c["overlay_cidr"],
        "jwt_groups_enabled": True,
        "jwt_groups_claim_name": "groups",
        "jwt_allow_groups": [c["login_group"]],
        "groups_propagation_enabled": True,
        "peer_login_expiration_enabled": True,
        "peer_login_expiration": 3600,
        "peer_inactivity_expiration_enabled": True,
        "peer_inactivity_expiration": 3600,
        "regular_users_view_blocked": True,
        "peer_expose_enabled": False,
        "peer_expose_groups": [],
        "auto_update_version": "disabled",
        "auto_update_always": False,
        "routing_peer_dns_resolution_enabled": False,
        "ipv6_enabled_groups": [],
    }


def port_forward_sources(cidrs: Sequence[str] | None) -> list[str]:
    """Node and CNI-bridge addresses that may open a port-forward. Not pod or Service CIDRs."""
    require(
        isinstance(cidrs, list) and 1 <= len(cidrs) <= PORT_FORWARD_SOURCES_MAX,
        "port-forward sources required",
    )
    cleaned: list[str] = []
    for cidr in cast("Sequence[str]", cidrs):
        network = ipaddress.ip_network(cidr, strict=True)
        require(
            network.version == IPV4 and network.prefixlen == FORWARDER_HOST_PREFIX,
            "port-forward source must be an IPv4 /32",
        )
        require(
            not network.overlaps(ipaddress.ip_network("10.43.0.0/16")),
            "service CIDR is not a port-forward source",
        )
        cleaned.append(str(network))
    require(len(cleaned) == len(set(cleaned)), "duplicate port-forward source")
    return cleaned


def ingress_allowed(policy: Document, source: str, port: int, protocol: str = "TCP") -> bool:
    """Return whether one ingress rule matches the source."""
    source_ip = ipaddress.ip_address(source)
    spec_section = cast("Document", policy["spec"])
    ingress_rules = cast("list[Document]", spec_section.get("ingress") or [])
    for rule in ingress_rules:
        ports = cast("list[Document] | None", rule.get("ports"))
        if ports and not any(
            item.get("port") == port and item.get("protocol", "TCP") == protocol for item in ports
        ):
            continue
        peers = rule.get("from")
        if not peers:
            return True
        for peer in cast("list[Document]", peers):
            block = cast("Document", peer.get("ipBlock") or {})
            if "cidr" not in block:
                continue
            network = ipaddress.ip_network(cast("str", block["cidr"]), strict=False)
            if source_ip not in network:
                continue
            if any(
                source_ip in ipaddress.ip_network(item, strict=False)
                for item in cast("list[str]", block.get("except") or [])
            ):
                continue
            return True
    return False


def manifests(
    c: Document,
    publication: str = "internal",
    port_forward_cidrs: Sequence[str] | None = None,
) -> list[dict[str, object]]:
    """Build the control-plane manifests only. No router, Secret, or Argo Application.

    Internal publication is the first apply: namespace, data PVC, server and
    dashboard Deployments, and a NetworkPolicy. No Service, Ingress, or NodePort.
    Without a Service the pod IP is still reachable, so the policy denies cluster
    ingress to port 80 and allows /health plus the audited port-forward sources.

    Edge publication adds the STUN NodePort and the netbird-edge Ingress later.
    The runtime secret stays in netbird-pilot and is not added to the Traefik watch list.
    For the server container the liveness probe is a plain TCP health socket: the
    combined v0.82.0 image never calls relay Server.Listen, so its generic relay
    checker permanently sees no listeners; discovery readiness exercises the
    actual management + embedded IdP endpoints instead, and relay/STUN health
    requires separate end-to-end acceptance before VPN use.
    """
    require(publication in ("internal", "edge"), "publication invalid")

    def obj(
        kind: str,
        name: str,
        namespace: str | None,
        api: str = "v1",
        **fields: object,
    ) -> dict[str, object]:
        meta = {"name": name}
        if namespace:
            meta["namespace"] = namespace
        return {"apiVersion": api, "kind": kind, "metadata": meta, **fields}

    result = [obj("Namespace", NS, None)]
    if publication == "edge":
        result.append(obj("Namespace", EDGE, None))
    for item in result:
        cast("dict[str, object]", item["metadata"])["labels"] = {
            "homelab.alchemmist.xyz/netbird": "control-plane"
        }
    result.append(
        obj(
            "PersistentVolumeClaim",
            "server-data",
            NS,
            spec={
                "storageClassName": c["storage_class"],
                "accessModes": ["ReadWriteOnce"],
                "resources": {"requests": {"storage": "5Gi"}},
            },
        )
    )
    base = "https://" + cast("str", c["management_fqdn"])
    env = {
        "NETBIRD_MGMT_API_ENDPOINT": base,
        "NETBIRD_MGMT_GRPC_API_ENDPOINT": base,
        "AUTH_AUDIENCE": "netbird-dashboard",
        "AUTH_CLIENT_ID": "netbird-dashboard",
        "AUTH_AUTHORITY": base + "/oauth2",
        "USE_AUTH0": "false",
        "AUTH_SUPPORTED_SCOPES": "openid profile email groups",
        "AUTH_REDIRECT_URI": "/nb-auth",
        "AUTH_SILENT_REDIRECT_URI": "/nb-silent-auth",
        "LETSENCRYPT_DOMAIN": "none",
    }
    for name in ["server", "dashboard"]:
        container = {
            "name": name,
            "image": image(name),
            "imagePullPolicy": "IfNotPresent",
            "resources": {
                "requests": {"cpu": "100m", "memory": "128Mi"},
                "limits": {"cpu": "1", "memory": "768Mi"},
            },
            "ports": [{"name": "http", "containerPort": 80}],
        }
        pod = {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "nodeSelector": {"kubernetes.io/hostname": c["management_node"]},
            "containers": [container],
        }
        if name == "server":
            pod["terminationGracePeriodSeconds"] = 60
            container.update(
                args=["--config", "/etc/netbird/config.yaml"],
                volumeMounts=[
                    {"name": "config", "mountPath": "/etc/netbird", "readOnly": True},
                    {"name": "data", "mountPath": "/var/lib/netbird"},
                ],
                readinessProbe={
                    "httpGet": {
                        "path": "/oauth2/.well-known/openid-configuration",
                        "port": 80,
                    },
                    "initialDelaySeconds": 5,
                    "periodSeconds": 10,
                },
                livenessProbe={
                    "tcpSocket": {"port": HEALTH_PORT},
                    "initialDelaySeconds": 20,
                    "periodSeconds": 20,
                },
            )
            container["ports"] = [
                *cast("list[dict[str, object]]", container["ports"]),
                {"name": "stun", "containerPort": STUN_PORT, "protocol": "UDP"},
                {"name": "health", "containerPort": HEALTH_PORT},
                {"name": "metrics", "containerPort": 9090},
            ]
            pod["volumes"] = [
                {
                    "name": "config",
                    "secret": {
                        "secretName": "netbird-runtime",
                        "defaultMode": 0o400,
                        "items": [{"key": "config.yaml", "path": "config.yaml"}],
                    },
                },
                {"name": "data", "persistentVolumeClaim": {"claimName": "server-data"}},
            ]
        else:
            container["env"] = [{"name": k, "value": v} for k, v in env.items()]
            container["readinessProbe"] = {"httpGet": {"path": "/", "port": 80}}
        result.append(
            obj(
                "Deployment",
                name,
                NS,
                "apps/v1",
                spec={
                    "replicas": 1,
                    "strategy": {"type": "Recreate"},
                    "selector": {"matchLabels": {"app": "netbird-" + name}},
                    "template": {
                        "metadata": {"labels": {"app": "netbird-" + name}},
                        "spec": pod,
                    },
                },
            )
        )
        if publication == "edge":
            result.append(
                obj(
                    "Service",
                    name,
                    NS,
                    spec={
                        "selector": {"app": "netbird-" + name},
                        "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
                    },
                )
            )
    if publication == "internal":
        sources = port_forward_sources(port_forward_cidrs)
        result.append(
            obj(
                "NetworkPolicy",
                "deny-cluster-signup",
                NS,
                "networking.k8s.io/v1",
                spec={
                    "podSelector": {},
                    "policyTypes": ["Ingress"],
                    "ingress": [
                        {"ports": [{"protocol": "TCP", "port": HEALTH_PORT}]},
                        {
                            "from": [{"ipBlock": {"cidr": cidr}} for cidr in sources],
                            "ports": [{"protocol": "TCP", "port": 80}],
                        },
                    ],
                },
            )
        )
        return result
    result.append(
        obj(
            "Service",
            "stun",
            NS,
            spec={
                "type": "NodePort",
                "externalTrafficPolicy": "Local",
                "selector": {"app": "netbird-server"},
                "ports": [
                    {
                        "name": "stun",
                        "port": STUN_PORT,
                        "targetPort": "stun",
                        "protocol": "UDP",
                        "nodePort": c["stun_node_port"],
                    }
                ],
            },
        )
    )
    result.extend(edge_manifests(c))
    return result


def forwarder_files(_c: Document) -> dict[str, str]:
    """In-namespace proxy. ipAllowList uses the socket address, not X-Forwarded-For.

    The deny rule blocks /api/setup and its descendants without a prefix
    collision; /api/setup-keys is an authenticated management API, not initial
    signup, so it is not part of DENY_PREFIXES.
    """
    server = "server." + NS + ".svc.cluster.local:80"
    dashboard = "dashboard." + NS + ".svc.cluster.local:80"
    static = {
        "entryPoints": {
            "web": {
                "address": ":8080",
                "transport": {"respondingTimeouts": {"readTimeout": "0s"}},
            },
            "h2c": {
                "address": ":8082",
                "transport": {"respondingTimeouts": {"readTimeout": "0s"}},
            },
            "ping": {"address": ":8081"},
        },
        "providers": {"file": {"filename": "/etc/traefik/dynamic.yaml"}},
        "ping": {"entryPoint": "ping"},
        "log": {"level": "INFO"},
    }
    deny = " || ".join(
        "Path(`/api/setup`) || PathPrefix(`/api/setup/`)"
        if path == "/api/setup"
        else "(PathPrefix(`/api/users/invites`) && !(Path(`/api/users/invites`) && Method(`GET`)))"
        if path == "/api/users/invites"
        else "PathPrefix(`" + path + "`)"
        for path in DENY_PREFIXES
    )
    dynamic = {
        "http": {
            "middlewares": {
                "deny-unclaimed-setup": {"ipAllowList": {"sourceRange": ["127.0.0.1/32"]}}
            },
            "serversTransports": {
                "http1": {"disableHTTP2": True},
                "h2c": {"disableHTTP2": False},
            },
            "services": {
                "management": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "serversTransport": "http1",
                        "servers": [{"url": "http://" + server}],
                    }
                },
                "management-h2c": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "serversTransport": "h2c",
                        "servers": [{"url": "h2c://" + server}],
                    }
                },
                "dashboard": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "serversTransport": "http1",
                        "servers": [{"url": "http://" + dashboard}],
                    }
                },
            },
            "routers": {
                "deny-setup": {
                    "entryPoints": ["web"],
                    "rule": deny,
                    "priority": 1000,
                    "middlewares": ["deny-unclaimed-setup"],
                    "service": "management",
                },
                "grpc-management": {
                    "entryPoints": ["h2c"],
                    "priority": 200,
                    "service": "management-h2c",
                    "rule": "PathPrefix(`" + GRPC_PREFIXES[0] + "`)",
                },
                "grpc-signal": {
                    "entryPoints": ["h2c"],
                    "priority": 200,
                    "service": "management-h2c",
                    "rule": "PathPrefix(`" + GRPC_PREFIXES[1] + "`)",
                },
                "websocket-management": {
                    "entryPoints": ["web"],
                    "priority": 200,
                    "service": "management",
                    "rule": "Path(`/ws-proxy/management`)",
                },
                "websocket-signal": {
                    "entryPoints": ["web"],
                    "priority": 200,
                    "service": "management",
                    "rule": "Path(`/ws-proxy/signal`)",
                },
                "relay": {
                    "entryPoints": ["web"],
                    "priority": 200,
                    "service": "management",
                    "rule": "Path(`/relay`)",
                },
                "api": {
                    "entryPoints": ["web"],
                    "priority": 100,
                    "service": "management",
                    "rule": "PathPrefix(`/api/`) || PathPrefix(`/oauth2/`)",
                },
                "dashboard": {
                    "entryPoints": ["web"],
                    "priority": 1,
                    "service": "dashboard",
                    "rule": "PathPrefix(`/`)",
                },
            },
        }
    }
    return {
        "static.yaml": yaml.safe_dump(static, sort_keys=False),
        "dynamic.yaml": yaml.safe_dump(dynamic, sort_keys=False),
    }


def edge_manifests(c: Document) -> list[Document]:
    """Build the netbird-edge manifests: ConfigMap, Deployment, Services, and Ingresses.

    Traefik reads the backend scheme from Service annotations, not Ingress
    annotations, so the separate edge-forwarder-grpc Service keeps REST and
    WebSocket on HTTP/1.1 while preserving native gRPC bidirectional streams
    (Signal sends response headers before any request DATA). WebSocket and REST
    stay on the lower-priority edge-forwarder ingress; native gRPC gets its own
    higher-priority h2c ingress.
    """
    files = forwarder_files(c)
    labels = {"app": "netbird-edge-forwarder"}
    docs = [obj_edge("ConfigMap", "edge-forwarder", data=files)]
    docs.append(
        obj_edge(
            "Deployment",
            "edge-forwarder",
            "apps/v1",
            spec={
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": labels},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "containers": [
                            {
                                "name": "forwarder",
                                "image": image("edge_forwarder"),
                                "imagePullPolicy": "IfNotPresent",
                                "args": ["--configFile=/etc/traefik/static.yaml"],
                                "ports": [
                                    {"name": "web", "containerPort": 8080},
                                    {"name": "h2c", "containerPort": 8082},
                                ],
                                "readinessProbe": {"httpGet": {"path": "/ping", "port": 8081}},
                                "resources": {
                                    "requests": {"cpu": "20m", "memory": "32Mi"},
                                    "limits": {"cpu": "200m", "memory": "128Mi"},
                                },
                                "volumeMounts": [
                                    {
                                        "name": "config",
                                        "mountPath": "/etc/traefik",
                                        "readOnly": True,
                                    }
                                ],
                            }
                        ],
                        "volumes": [{"name": "config", "configMap": {"name": "edge-forwarder"}}],
                    },
                },
            },
        )
    )
    docs.append(
        obj_edge(
            "Service",
            "edge-forwarder",
            spec={
                "selector": labels,
                "ports": [
                    {"name": "web", "port": 8080, "targetPort": "web"},
                    {"name": "h2c", "port": 8082, "targetPort": "h2c"},
                ],
            },
        )
    )
    grpc_service = obj_edge(
        "Service",
        "edge-forwarder-grpc",
        spec={
            "selector": labels,
            "ports": [{"name": "h2c", "port": 8082, "targetPort": "h2c"}],
        },
    )
    cast("Document", grpc_service["metadata"])["annotations"] = {
        "traefik.ingress.kubernetes.io/service.serversscheme": "h2c"
    }
    docs.append(grpc_service)
    docs.append(
        ingress(
            c,
            "netbird-http",
            ["/ws-proxy/", "/relay", "/api/", "/oauth2/", "/"],
            8080,
            None,
            "10",
        )
    )
    docs.append(ingress(c, "netbird-grpc", list(GRPC_PREFIXES), 8082, "h2c", "200"))
    return docs


def obj_edge(kind: str, name: str, api: str = "v1", **fields: object) -> dict[str, object]:
    """Build a netbird-edge namespace manifest object with control-plane labels."""
    return {
        "apiVersion": api,
        "kind": kind,
        "metadata": {
            "name": name,
            "namespace": EDGE,
            "labels": {"homelab.alchemmist.xyz/netbird": "control-plane"},
        },
        **fields,
    }


def ingress(
    c: Document,
    name: str,
    paths: Sequence[str],
    port: int,
    scheme: str | None,
    priority: str,
) -> dict[str, object]:
    """Build one netbird-edge Ingress object for the given edge path rules."""
    annotations = {
        "traefik.ingress.kubernetes.io/router.entrypoints": "websecure",
        "traefik.ingress.kubernetes.io/router.priority": priority,
    }
    require(scheme in (None, "h2c"), "unsupported edge backend scheme")
    backend = "edge-forwarder-grpc" if scheme == "h2c" else "edge-forwarder"
    body = obj_edge(
        "Ingress",
        name,
        "networking.k8s.io/v1",
        spec={
            "ingressClassName": c["ingress_class"],
            "tls": [{"hosts": [c["management_fqdn"]], "secretName": c["tls_secret_name"]}],
            "rules": [
                {
                    "host": c["management_fqdn"],
                    "http": {
                        "paths": [
                            {
                                "path": path,
                                "pathType": "Prefix",
                                "backend": {
                                    "service": {
                                        "name": backend,
                                        "port": {"number": port},
                                    }
                                },
                            }
                            for path in paths
                        ]
                    },
                }
            ],
        },
    )
    cast("Document", body["metadata"])["annotations"] = annotations
    return body


def validate_internal(c: Document) -> Document:
    """Validate first-stage inputs. DNS, STUN, and Ingress reviews belong to edge publication."""
    require(c.get("schema_version") == 1, "unsupported schema_version")
    require(
        hostname(c["management_fqdn"]),
        "management_fqdn: approved public FQDN required",
    )
    for key in ["management_node", "storage_class"]:
        require(identifier(c[key]), key + ": reviewed Kubernetes identifier required")
    reviews_value = c.get("review")
    require(isinstance(reviews_value, dict), "review gates required")
    reviews = cast("Document", reviews_value)
    for key in INTERNAL_REVIEWS:
        require(reviews.get(key) is True, "internal review not explicitly true: " + key)
    return c


def validate_control_plane(c: Document) -> Document:
    """Validate edge publication inputs. Router placement and resource grants not required."""
    require(c.get("schema_version") == 1, "unsupported schema_version")
    require(
        hostname(c["management_fqdn"]),
        "management_fqdn: approved public FQDN required",
    )
    for key in ["management_node", "tls_secret_name", "storage_class", "ingress_class"]:
        require(identifier(c[key]), key + ": reviewed Kubernetes identifier required")
    require(
        type(c["stun_node_port"]) is int
        and STUN_NODE_PORT_MIN <= c["stun_node_port"] <= STUN_NODE_PORT_MAX,
        "stun_node_port: reviewed free UDP NodePort required",
    )
    reviews_value = c.get("review")
    require(isinstance(reviews_value, dict), "review gates required")
    reviews = cast("Document", reviews_value)
    for key in CONTROL_REVIEWS:
        require(reviews.get(key) is True, "control-plane review not explicitly true: " + key)
    return c


def router_compose(c: Document, peer: Document) -> Document:
    """Build the compose document for one SSH routing-peer NetBird router."""
    return {
        "services": {
            "routing-peer": {
                "image": image("client"),
                "restart": "unless-stopped",
                "network_mode": "host",
                "cap_add": ["NET_ADMIN", "SYS_ADMIN", "SYS_RESOURCE"],
                "devices": ["/dev/net/tun:/dev/net/tun"],
                "environment": {
                    "NB_MANAGEMENT_URL": "https://" + cast("str", c["management_fqdn"]),
                    "NB_SETUP_KEY_FILE": "/run/secrets/setup_key",
                    "NB_HOSTNAME": peer["name"],
                    "NB_INTERFACE_NAME": "nb-pilot0",
                    "NB_WIREGUARD_PORT": "51840",
                    "NB_DISABLE_DNS": "true",
                    "NB_ALLOW_SERVER_SSH": "false",
                    "NB_LOG_FILE": "console",
                },
                "volumes": ["netbird-state:/etc/netbird"],
                "secrets": ["setup_key"],
                "logging": {
                    "driver": "json-file",
                    "options": {"max-size": "10m", "max-file": "2"},
                },
            }
        },
        "volumes": {"netbird-state": {}},
        "secrets": {
            "setup_key": {
                "file": "${NETBIRD_SETUP_KEY_FILE:?protected runtime setup-key file required}"
            }
        },
    }


def access_requests(c: Document, bindings: Document, snapshot: Document) -> list[Document]:
    """Compile only against reviewed IDs from an EMPTY, dedicated pilot account/network."""
    require(
        set(snapshot) == {"policies", "routes", "groups", "peers", "networks"},
        "snapshot keys invalid",
    )
    require(
        snapshot["policies"] == [] and snapshot["routes"] == [],
        "remove DEFAULT/other policies and legacy routes BEFORE enrolling pilot devices",
    )
    require(
        set(bindings) == {"network_id", "source_groups", "resource_groups", "peer_ids"},
        "binding keys invalid",
    )
    resource_items = cast("list[Document]", c["resources"])
    peer_items = cast("list[Document]", c["routing_peers"])
    bound_sources = cast("dict[str, str]", bindings["source_groups"])
    bound_resources = cast("dict[str, str]", bindings["resource_groups"])
    bound_peers = cast("dict[str, str]", bindings["peer_ids"])
    groups = sorted({cast("str", r["source_group"]) for r in resource_items})
    require(
        set(cast("Mapping[str, object]", bindings["source_groups"])) == set(groups),
        "exact source group bindings required",
    )
    require(
        set(cast("Mapping[str, object]", bindings["resource_groups"]))
        == {r["name"] for r in resource_items},
        "exact resource group bindings required",
    )
    require(
        set(cast("Mapping[str, object]", bindings["peer_ids"])) == {p["name"] for p in peer_items},
        "exact one SSH routing peer ID binding required",
    )
    values: list[object] = [bindings["network_id"]] + [
        v
        for key in ["source_groups", "resource_groups", "peer_ids"]
        for v in cast("Mapping[str, object]", bindings[key]).values()
    ]
    require(
        all(text(v) and re.fullmatch(r"[a-z0-9]{10,64}", v) for v in values),
        "real API IDs required, no placeholders",
    )
    require(
        len(values) == len(set(values)),
        "IDs must be distinct; never bind All/shared resource groups",
    )
    networks = cast("list[Document]", snapshot["networks"])
    require(len(networks) == 1, "dedicated empty pilot Network required")
    pilot = networks[0]
    require(
        pilot.get("id") == bindings["network_id"]
        and pilot.get("name") == "netbird-pilot"
        and all(
            type(pilot.get(k)) is list and pilot[k] == []
            for k in ["routers", "resources", "policies"]
        )
        and type(pilot.get("routing_peers_count")) is int
        and pilot["routing_peers_count"] == 0,
        "complete current API response for an empty pilot Network required; "
        "no replay/partial deployment",
    )
    for key, names in [
        ("source_groups", groups),
        ("resource_groups", [r["name"] for r in resource_items]),
    ]:
        bound_groups = bound_sources if key == "source_groups" else bound_resources
        snapshot_groups = cast("list[Document]", snapshot["groups"])
        for name in cast("list[str]", names):
            found = [g for g in snapshot_groups if g["id"] == bound_groups[name]]
            expected = name if key == "source_groups" else "pilot-resource-" + name
            require(
                len(found) == 1
                and found[0]["name"] == expected
                and expected != "All"
                and len([g for g in snapshot_groups if g.get("name") == expected]) == 1,
                "group ID/name mismatch; All/shared groups forbidden",
            )
            if key == "source_groups":
                require(
                    found[0].get("issued") == "jwt",
                    "source groups must originate from JWT, not matching API names",
                )
            if key == "resource_groups":
                require(
                    found[0].get("issued") == "api"
                    and all(
                        type(found[0].get(k)) is list and found[0][k] == []
                        for k in ["peers", "resources"]
                    ),
                    "destination groups must be complete, "
                    "API-issued empty dedicated resource groups",
                )
    snapshot_peers = cast("list[Document]", snapshot["peers"])
    for peer in peer_items:
        found = [p for p in snapshot_peers if p["id"] == bound_peers[cast("str", peer["name"])]]
        require(
            len(found) == 1 and found[0]["name"] == peer["name"],
            "routing peer ID/name mismatch",
        )
    network = "/api/networks/" + cast("str", bindings["network_id"])
    requests: list[Document] = [
        {
            "method": "POST",
            "path": network + "/routers",
            "body": {
                "peer": bound_peers[cast("str", p["name"])],
                "metric": p["metric"],
                "masquerade": True,
                "enabled": True,
            },
        }
        for p in peer_items
    ]
    for r in resource_items:
        group = bound_resources[cast("str", r["name"])]
        requests.append(
            {
                "method": "POST",
                "path": network + "/resources",
                "body": {
                    "name": r["name"],
                    "address": r["address"],
                    "enabled": True,
                    "groups": [group],
                },
            }
        )
        requests.append(
            {
                "method": "POST",
                "path": "/api/policies",
                "body": {
                    "name": "pilot-" + cast("str", r["name"]),
                    "enabled": True,
                    "rules": [
                        {
                            "name": r["name"],
                            "enabled": True,
                            "action": "accept",
                            "bidirectional": False,
                            "protocol": "tcp",
                            "ports": [str(p) for p in cast("list[object]", r["ports"])],
                            "sources": [bound_sources[cast("str", r["source_group"])]],
                            "destinations": [group],
                        }
                    ],
                },
            }
        )
    return requests


def dump(path: Path, value: object, *, yaml_format: bool = False, private: bool = False) -> None:
    """Write one value as YAML or JSON, refusing to overwrite existing files.

    Creation is O_CREAT | O_EXCL with no symlink following, so runtime output
    must land on a protected local tmpfs.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(path, flags, 0o600 if private else 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(
            yaml.safe_dump(value, sort_keys=False)
            if yaml_format
            else json.dumps(value, indent=2) + "\n"
        )


def render_control_plane(c: Document, out: Path, port_forward_cidrs: Sequence[str]) -> None:
    """Write the internal-only manifests. Does not write Services, Ingress, or routers."""
    validate_internal(c)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (out / "management.yaml").open("w") as f:
        yaml.safe_dump_all(manifests(c, "internal", port_forward_cidrs), f, sort_keys=False)


def render(c: Document, out: Path) -> None:
    """Write the edge manifests and derived artifacts into a fresh output directory.

    Host-router generation is a separate artifact; router_compose keeps the old
    interface for the SSH routing peer only.
    """
    require(
        not any(existing_node_host(p["host"]) for p in cast("list[Document]", c["routing_peers"])),
        "existing-node router artifacts are generated separately; "
        "this compiler does not write them",
    )
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (out / "management.yaml").open("w") as f:
        yaml.safe_dump_all(manifests(c, "edge"), f, sort_keys=False)
    dump(out / "account-settings.merge.json", account_settings(c))
    dump(
        out / "access-intent.json",
        {
            "network": "netbird-pilot",
            "routers": c["routing_peers"],
            "resources": c["resources"],
        },
    )
    dump(
        out / "oidc-public.json",
        {
            "type": "oidc",
            "name": "Authentik pilot",
            "issuer": c["authentik_issuer"],
            "client_id": c["oidc_client_id"],
        },
    )
    for p in cast("list[Document]", c["routing_peers"]):
        name = cast("str", p["name"])
        dump(out / (name + ".compose.yaml"), router_compose(c, p), yaml_format=True)


def verify_images() -> None:
    """Verify locked image pins against the Docker Hub registry without mutating state."""
    for name, item in json.loads(LOCK.read_text())["images"].items():
        if item.get("skip_registry_verify"):
            require(
                item.get("reference", "").endswith("@" + item["digest"]),
                name + ": digest reference required",
            )
            print(name + ": chart reference pin, registry re-fetch skipped")
            continue
        token_url = (
            "https://auth.docker.io/token?service=registry.docker.io&scope=repository:"
            + item["repository"]
            + ":pull"
        )
        with urllib.request.urlopen(token_url, timeout=25) as r:
            token = json.load(r)["token"]
        url = "https://registry-1.docker.io/v2/" + item["repository"] + "/manifests/" + item["tag"]
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": (
                    "application/vnd.oci.image.index.v1+json, "
                    "application/vnd.docker.distribution.manifest.list.v2+json"
                ),
            },
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read()
            require(
                r.headers["Docker-Content-Digest"]
                == item["digest"]
                == "sha256:" + hashlib.sha256(raw).hexdigest(),
                name + ": registry tag/index no longer matches lock",
            )
        entries = json.loads(raw)["manifests"]
        for arch in ["amd64", "arm64"]:
            require(
                any(
                    x["platform"] == {"os": "linux", "architecture": arch}
                    and x["digest"] == item["linux_" + arch]
                    for x in entries
                ),
                name + ": platform digest mismatch",
            )
        print(name + ": verified registry index and Linux amd64/arm64 pins")


def main() -> None:
    """Parse argv, run the selected compiler command, and emit the local artifact reports.

    The __main__ error handler never includes input values, server responses, or
    environment secrets in error output.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "command",
        choices=[
            "validate",
            "render",
            "render-control-plane",
            "runtime-config",
            "compile-access",
            "verify-images",
        ],
    )
    p.add_argument("--inputs", type=Path, default=ROOT / "deploy/netbird/pilot.inputs.json")
    p.add_argument("--out", type=Path)
    p.add_argument("--bindings", type=Path)
    p.add_argument("--snapshot", type=Path)
    p.add_argument("--auth-mode", choices=["bootstrap", "idp-only"], default="bootstrap")
    p.add_argument("--connector-witness", type=Path)
    p.add_argument("--port-forward-cidr", action="append")
    a = p.parse_args()
    if a.command == "verify-images":
        verify_images()
        return
    raw = json.loads(a.inputs.read_text())
    if a.command == "render-control-plane":
        require(a.out is not None, "--out required")
        require(a.port_forward_cidr, "port-forward sources required")
        require(
            not a.out.resolve().is_relative_to(ROOT),
            "--out must be outside the Git worktree (including runtime secrets)",
        )
        render_control_plane(raw, a.out, a.port_forward_cidr)
        print("Local internal control-plane files written; nothing applied and no network granted")
        return
    c = validate(raw)
    if a.command == "validate":
        print("Inputs valid; NOT evidence of deployment or acceptance")
        return
    require(a.out is not None, "--out required")
    require(
        not a.out.resolve().is_relative_to(ROOT),
        "--out must be outside the Git worktree (including runtime secrets)",
    )
    if a.command == "render":
        render(c, a.out)
    elif a.command == "runtime-config":
        if a.auth_mode == "idp-only":
            require(
                a.connector_witness is not None,
                "connector witness required before disabling local auth",
            )
            witness_ready(a.connector_witness)
        secrets = {
            key: os.environ.get(key, "")
            for key in ["NB_RELAY_SECRET", "NB_COOKIE_KEY", "NB_STORE_KEY"]
        }
        require(
            all(text(v) and len(v) >= SECRET_BYTE_LENGTH for v in secrets.values()),
            "runtime secrets missing or too short",
        )
        for key in ["NB_COOKIE_KEY", "NB_STORE_KEY"]:
            try:
                decoded = base64.b64decode(secrets[key], validate=True)
            except ValueError:
                decoded = b""
            require(
                len(decoded) == SECRET_BYTE_LENGTH,
                key + ": base64-encoded 32 random bytes required",
            )
        require(
            len(set(secrets.values())) == DISTINCT_SECRET_COUNT,
            "runtime secrets must be distinct",
        )
        dump(
            a.out,
            server_config(c, secrets, a.auth_mode),
            yaml_format=True,
            private=True,
        )
    else:
        require(
            a.bindings is not None and a.snapshot is not None,
            "--bindings and --snapshot required; compiler never calls production APIs",
        )
        dump(
            a.out,
            access_requests(
                c,
                json.loads(a.bindings.read_text()),
                json.loads(a.snapshot.read_text()),
            ),
        )
    print("Local files written; nothing applied")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(
            "BLOCKED: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__),
            file=sys.stderr,
        )
        sys.exit(2)
