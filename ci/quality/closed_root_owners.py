"""Compile narrowly reviewed root HTTP admissions from the owner's complete Argo render.

Reviewed document counts (one constant per owner render) pin the admission
set: any drift changes that set. Each ROOTS entry fixes the namespace,
resource name, approved host, pin, Service port, upstream port and target
Pod selector; the table is reviewed, and a new label cannot add entries.
"""

import argparse
import hashlib
import json
import re
import subprocess
from copy import deepcopy
from typing import Final

import yaml

from ci.quality.closed_argocd_backend import eligible as argo_eligible
from ci.quality.closed_root_backend import Obj, entries, plain, view
from ci.quality.closed_status_owner import render_status
from ci.quality.public_web import CATALOG as _PUBLIC_WEB_CATALOG
from ci.quality.public_web import ROOT

APP: Final = "format-quorum"
Docs = list[Obj]
CATALOG: Final = _PUBLIC_WEB_CATALOG
HOST = "fq.alchemmist.xyz"
PIN = "format-quorum-tls"
OUTPUT = ROOT / "deploy/public-web/closed-root-owners.yaml"
FORMAT_QUORUM_DOCUMENT_COUNT = 6
VENICE_DOCUMENT_COUNT = 8
_FRONTEND_ROUTE = {"traefik.ingress.kubernetes.io/router.priority": "1"}
PUBLIC_WEB_LABEL = "homelab.alchemmist.xyz/public-web"


ROOTS = {
    "blog": (
        "blog",
        "blog",
        "www.alchemmist.xyz",
        "blog-tls",
        80,
        8080,
        {"app.kubernetes.io/name": "blog", "app.kubernetes.io/instance": "blog"},
    ),
    **{
        app: (
            app,
            app,
            app + ".alchemmist.xyz",
            app + "-tls",
            80,
            "http" if app == "wishlist" else 8000,
            {"app.kubernetes.io/name": app, "app.kubernetes.io/instance": app},
        )
        for app in ("lms", "wishlist")
    },
    "pr-agent": (
        "pr-agent",
        "pr-agent",
        "pr-agent.socrat.alchemmist.xyz",
        "pr-agent-tls",
        80,
        "http",
        {"app": "pr-agent"},
    ),
    "venice-api": (
        "venice-api",
        "venice-api",
        "venice.socrat.alchemmist.xyz",
        "venice-api-tls",
        8080,
        8080,
        {"app": "venice-browser-candidate"},
    ),
    "remark42": (
        "remark42",
        "remark42",
        "remark42.alchemmist.xyz",
        "remark42-tls",
        80,
        "http",
        {"app": "remark42"},
    ),
    "umami": ("umami", "umami", "umami.alchemmist.xyz", "umami-tls", 80, "http", {"app": "umami"}),
    "img-proxy": (
        "img-proxy",
        "img-proxy",
        "img.alchemmist.xyz",
        "img-proxy-tls",
        80,
        8080,
        {"app.kubernetes.io/name": "img-proxy", "app.kubernetes.io/instance": "img-proxy"},
    ),
    APP: (
        APP,
        APP,
        HOST,
        PIN,
        80,
        3000,
        {"app.kubernetes.io/name": APP, "app.kubernetes.io/instance": APP},
    ),
    "wiki-runtime": (
        "wiki",
        "wiki-runtime-wiki",
        "wiki.socrat.alchemmist.xyz",
        "wiki-tls",
        8080,
        "http",
        {"app.kubernetes.io/name": "hugo-docs-wiki", "app.kubernetes.io/instance": "wiki-runtime"},
    ),
    "monori": (
        "monori",
        "monori",
        "monori.alchemmist.xyz",
        "monori-tls",
        80,
        "http",
        {"app": "monori"},
    ),
}


def eligible(
    items: Docs,
    catalog: Obj,
    *,
    owner: str = APP,
) -> bool:
    """Only translate the complete reviewed root matcher and exact upstream contract.

    Per-owner review facts enforced below:

    * img-proxy and remark42 are one two-container Pod whose nginx privacy
      config and VPN sidecar must be reviewed together, and no additional
      workload may share this egress selector; the reviewed Deployment binds
      the named http port to remark42 itself, not to its service-vpn sidecar,
      and credential data is never inspected. The reviewed document count
      (one constant per owner render) is an exact admission-set guard.
    * venice-api is only an HTTP bridge, never browser control or egress;
      switching back to the legacy Deployment needs a separate review
      rather than a fallback, and its reviewed document count is likewise an
      exact admission-set guard.
    * pr-agent admits only the reviewed GitHub application server; the
      separate redelivery job must never acquire the label selected by the
      closed egress policy.
    * umami renders the release's own zero-RBAC account: no Role,
      RoleBinding, ClusterRole or ClusterRoleBinding exists, and it projects
      no API token. Admission still rejects any other object, so no new
      workload, route or credential reference can join this egress selector;
      its exact shape is pinned separately in
      tests/fast/test_zero_rbac_workload_accounts.py, and the Deployment that
      this route guards stays digest-pinned in
      services/public_entry/routes/umami.py.
    * the owner Ingress is validated completely, and only www is emitted
      by the closed chart.
    """
    ns, name, host, pin, svc_port, target_port, selector = ROOTS[owner]
    wiki = owner == "wiki-runtime"
    if view(view(catalog["hosts"]).get(ns, {})).get(host) != {
        "dns": "managed",
        "tlsSourceName": pin,
    }:
        return False
    if owner == "wishlist":
        items = _wishlist_web(items)
    if owner in {"img-proxy", "remark42"}:
        expected = {
            (
                "Deployment",
                name,
            ): "318bac4609c6859e35d4761bd62f47682dc6293882041ffbd84797e54a40e2da",
            (
                "ConfigMap",
                name + "-nginx",
            ): "28c2a1c488724fe2cf5c512099c2f1685e0df6d7f5895407272553cc7cfb03fe",
            (
                "ConfigMap",
                name + "-service-vpn",
            ): "b8be043fe7fd946012b1b8c47b90e2c9b2adbb71aeb12e80bd8e316679f8cefa",
        }
        extras = {("ServiceAccount", name)}
        if owner == "remark42":
            expected = {
                (
                    "Deployment",
                    name,
                ): "015ba505574bb08ebe6527dc3bc36e366c3ef0f62dd4c192a0b6706eab1211a8",
                (
                    "ConfigMap",
                    name + "-service-vpn",
                ): "4ef505913b63e6a163380bbb02a5ee5da6892d79acae78bdf45e63e6059fee49",
            }
            extras = {("Secret", name + "-env"), ("PersistentVolumeClaim", name + "-data")}
        keys = [(plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items]
        if len(keys) != FORMAT_QUORUM_DOCUMENT_COUNT or set(keys) != set(expected) | extras | {
            ("Ingress", name),
            ("Service", name),
        }:
            return False
        for key, d in zip(keys, items, strict=True):
            if (
                key in expected
                and hashlib.sha256(
                    json.dumps(d, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                != expected[key]
            ):
                return False
    if owner == "venice-api":
        candidate = "venice-browser-candidate"
        reviewed = {
            (
                "Deployment",
                candidate,
            ): "0b279dac03133c033fe47e51464b258ba01c6925243bfdb524a87a68fe72c01d",
            (
                "Deployment",
                name,
            ): "d1a9e9d132a880a312d3130ea3e06b65eb10ff570b33d8fcb993dcd64b6af61f",
            (
                "NetworkPolicy",
                candidate,
            ): "3cc89643dcaa890398f1cbd1c4ad5a210a22c0a433d03040b5027f91ed5dbec4",
        }
        keys = [(plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items]
        if len(keys) != VENICE_DOCUMENT_COUNT or set(keys) != set(reviewed) | {
            ("Ingress", name),
            ("Service", name),
            ("ServiceAccount", name),
            ("StorageClass", "venice-browser-retain"),
            ("PersistentVolumeClaim", "venice-browser-profile"),
        }:
            return False
        for key, d in zip(keys, items, strict=True):
            if (
                key in reviewed
                and hashlib.sha256(
                    json.dumps(d, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                != reviewed[key]
            ):
                return False
    if owner == "pr-agent":
        redelivery = name + "-webhook-redelivery"
        if sorted((plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items) != sorted(
            [
                ("Ingress", name),
                ("Service", name),
                ("Deployment", name),
                ("CronJob", redelivery),
                ("ConfigMap", redelivery),
                ("ConfigMap", name + "-routing"),
                ("PersistentVolumeClaim", name + "-routes"),
            ]
        ):
            return False
        job = view(
            view(
                view(view(next(d for d in items if d["kind"] == "CronJob")["spec"])["jobTemplate"])[
                    "spec"
                ]
            )["template"]
        )
        if selector.items() <= view(view(job.get("metadata", {})).get("labels", {})).items():
            return False
    if owner == "umami" and sorted(
        (plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items
    ) != [
        ("Deployment", name),
        ("Ingress", name),
        ("Service", name),
        ("ServiceAccount", name),
    ]:
        return False
    if owner == "blog" and sorted(
        (plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items
    ) != [
        ("ConfigMap", name + "-tree"),
        ("Deployment", name),
        ("Ingress", name),
        ("Service", name),
        ("ServiceAccount", name),
    ]:
        return False
    owners = [d for d in items if d["kind"] == "Ingress"]
    services = [
        d for d in items if d["kind"] == "Service" and plain(view(d["metadata"])["name"]) == name
    ]
    if (
        len(owners) != (2 if owner == "wishlist" else 1)
        or len(services) != 1
        or any(
            d["kind"] in {"IngressRoute", "HTTPRoute", "IngressRouteTCP", "TLSRoute"} for d in items
        )
    ):
        return False
    named = [d for d in owners if plain(view(d["metadata"])["name"]) == name]
    if len(named) != 1:
        return False
    ing, svc = named[0], services[0]
    if any(
        plain(view(d["metadata"])["name"]) != name
        or view(d["metadata"]).get("namespace", ns if wiki else None) != ns
        for d in (ing, svc)
    ):
        return False
    if (
        (target_port == "http" and owner != "remark42") or owner in {"lms", "blog"}
    ) and not _named_runtime(items, ns, name, selector, host, wiki=wiki):
        return False
    if owner == "wishlist":
        return _wishlist_split(items, ns, name, host, pin, svc_port, selector, owners)
    port = {"name": "http"} if wiki else {"number": svc_port}
    source_hosts = ["alchemmist.xyz", host] if owner == "blog" else [host]
    return (
        ing["apiVersion"] == "networking.k8s.io/v1"
        and svc["apiVersion"] == "v1"
        and view(view(ing["metadata"]).get("labels", {})).get(PUBLIC_WEB_LABEL) == "true"
        and view(ing["metadata"]).get("annotations")
        == {"cert-manager.io/cluster-issuer": "letsencrypt-http01"}
        and ing["spec"]
        == {
            "ingressClassName": "traefik",
            "tls": [{"hosts": source_hosts, "secretName": pin}],
            "rules": [
                {
                    "host": source_host,
                    "http": {
                        "paths": [
                            {
                                "path": "/",
                                "pathType": "Prefix",
                                "backend": {"service": {"name": name, "port": port}},
                            }
                        ]
                    },
                }
                for source_host in source_hosts
            ],
        }
        and not view(svc["metadata"]).get("annotations")
        and svc["spec"]
        == {
            "selector": selector,
            "ports": [
                {
                    "name": "http",
                    "port": svc_port,
                    "targetPort": target_port,
                },
                *(
                    [{"name": "metrics", "port": 8001, "targetPort": "metrics"}]
                    if owner == "wishlist"
                    else []
                ),
            ],
        }
    )


def _named_runtime(
    items: Docs,
    ns: str,
    name: str,
    selector: dict[str, str],
    host: str,
    *,
    wiki: bool,
) -> bool:
    workloads = [
        d
        for d in items
        if d["kind"] in {"Deployment", "DaemonSet", "StatefulSet", "Job", "ReplicaSet"}
        and view(d["metadata"]).get("namespace", ns if wiki else None) == ns
        and all(
            view(view(view(view(d["spec"])["template"]).get("metadata", {})).get("labels", {})).get(
                k
            )
            == v
            for k, v in selector.items()
        )
    ]
    if (
        len(workloads) != 1
        or workloads[0]["kind"] != "Deployment"
        or plain(view(workloads[0]["metadata"])["name"]) != name
    ):
        return False
    template = view(view(workloads[0]["spec"])["template"])
    pod = view(template["spec"])
    containers = [view(c) for c in entries(pod["containers"])]
    if (
        view(template["metadata"])["labels"] != selector
        or pod.get("hostNetwork")
        or len(containers) != 1
    ):
        return False
    c = containers[0]
    if ns == "blog":
        return c["name"] == name and c.get("ports") == [{"containerPort": 8080}]
    if ns == "pr-agent":
        return (
            c["name"] == name
            and c.get("ports") == [{"name": "http", "containerPort": 3000}]
            and hashlib.sha256(
                json.dumps(workloads[0], sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            == "4c6179b588f75111d0baf76a4b4981280daf326eb347a262f905887b09f70467"
        )
    if ns == "umami":
        return (
            c["name"] == name
            and c.get("ports") == [{"name": "http", "containerPort": 3000}]
            and not c.get("args")
            and not c.get("command")
        )
    if ns == "wishlist":
        return c["name"] == ns and c.get("ports") == [
            {"name": "http", "containerPort": 8000},
            {"name": "metrics", "containerPort": 8001},
        ]
    if ns == "lms":
        return c["name"] == ns and c.get("ports") == [{"containerPort": 8000}]
    if not wiki:
        return c["name"] == "front" and c.get("ports") == [{"name": "http", "containerPort": 8000}]
    return (
        c["name"] == "wiki"
        and c.get("ports") == [{"name": "http", "containerPort": 8080}]
        and [view(v) for v in entries(c["env"]) if view(v)["name"] == "WIKI_PUBLIC"]
        == [{"name": "WIKI_PUBLIC", "value": "true"}]
        and [view(v) for v in entries(c["env"]) if view(v)["name"] == "PUBLIC_ORIGIN"]
        == [{"name": "PUBLIC_ORIGIN", "value": "https://" + host}]
    )


def owner_render(*, owner: str = APP) -> Docs:
    """Helm-render one reviewed owner release with its exact parameter matrix."""
    ns = ROOTS[owner][0]
    release = owner
    path, file = (
        ("deploy/wiki-runtime/chart", "../values.yaml")
        if owner == "wiki-runtime"
        else (f"charts/{owner}", f"../../deploy/{owner}/values.yaml")
    )
    spec = yaml.safe_load((ROOT / f"deploy/argocd/apps/{release}.yaml").read_text())["spec"]
    src = view(spec["source"])
    files = [file, "alert-graphs.values.yaml"] if owner == "lms" else [file]
    if owner in {"img-proxy", "umami", "remark42", "pr-agent"}:
        files = []
    params = [view(p) for p in entries(view(src.get("helm", {})).get("parameters", []))]
    reviewed_params: list[list[dict[str, str]]] = [[]]
    if owner == "pr-agent":
        reviewed_params.append([{"name": "publicWebHost", "value": ROOTS[owner][2]}])
    if owner in {"lms", "wishlist", "img-proxy", "umami", "remark42", "venice-api"}:
        reviewed_params.extend([[{"name": "publicWeb", "value": v}] for v in ("true", "false")])
    if (
        params not in reviewed_params
        or "sources" in spec
        or src
        != {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": "main",
            "path": path,
            "helm": {
                "releaseName": release,
                **({"valueFiles": files} if files else {}),
                "parameters": params,
            },
        }
        or spec["destination"] != {"namespace": ns, "server": "https://kubernetes.default.svc"}
    ):
        msg = "unreviewed owner release inputs"
        raise ValueError(msg)
    chart = ROOT / path
    command = ["helm", "template", release, str(chart), "-n", ns]
    for value_file in files:
        command.extend(["-f", str(chart / value_file)])
    for param in params:
        command.extend(["--set", plain(param["name"]) + "=" + plain(param["value"])])
    raw = subprocess.check_output(command)

    return [d for d in yaml.safe_load_all(raw) if d]


def render() -> str:
    """Compile the closed-root admission bitmap for every reviewed owner."""
    catalog = yaml.safe_load(CATALOG.read_text())
    bits = {
        k: eligible(owner_render(owner=w), catalog, owner=w)
        for k, w in [
            ("closedBlog", "blog"),
            ("closedFormatQuorum", APP),
            ("closedWiki", "wiki-runtime"),
            ("closedMonori", "monori"),
            ("closedPrAgent", "pr-agent"),
            ("closedVenice", "venice-api"),
            ("closedRemark", "remark42"),
            ("closedUmami", "umami"),
            ("closedImg", "img-proxy"),
            ("closedLms", "lms"),
            ("closedWishlist", "wishlist"),
        ]
    }
    bits.update(render_status(catalog))
    bits["closedArgo"] = argo_eligible(catalog)
    return "# Generated by python -m ci.quality.closed_root_owners\n" + yaml.safe_dump(bits)


def main() -> int:
    """Write or check the generated closed-root admission bitmap."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    value = render()
    if args.check:
        return int(not OUTPUT.is_file() or OUTPUT.read_text() != value)
    OUTPUT.write_text(value)
    return 0


def _wishlist_web(items: Docs) -> Docs:
    """Admit only pinned notification variants before checking the twelve web objects.

    Compare complete opt-in Deployments and worker policy. Only the common
    Wishlist release digest may vary. Project the HTTP sidecar out of the web
    port check on a copy, never modifying the caller's render.
    """
    worker = "wishlist-bot-worker"
    apis = [
        d for d in items if d["kind"] == "Deployment" and view(d["metadata"])["name"] == "wishlist"
    ]
    if len(apis) != 1:
        return []
    api = apis[0]
    extras = [d for d in items if view(d["metadata"])["name"] == worker]
    template = view(view(api["spec"])["template"])
    containers = entries(view(template["spec"])["containers"])
    if not containers:
        return []
    web = view(containers[0])
    if (
        not extras
        and len(containers) == 1
        and not any(
            view(e).get("name") == "WISHLIST_BOT_TRANSPORT" for e in entries(web.get("env", []))
        )
    ):
        return items
    image = plain(web["image"])
    if not re.fullmatch(
        r"harbor\.socrat\.alchemmist\.xyz/wishlist/wishlist@sha256:[a-f0-9]{64}", image
    ):
        return []
    reviewed = deepcopy([api, *sorted(extras, key=lambda d: plain(d["kind"]))])
    for doc in reviewed:
        if doc["kind"] == "Deployment":
            pod = view(view(view(doc["spec"])["template"])["spec"])
            for container in entries(pod["containers"]) + entries(pod.get("initContainers", [])):
                if view(container).get("image") != image:
                    return []
                view(container)["image"] = "<release>"
    digest = hashlib.sha256(json.dumps(reviewed, sort_keys=True, separators=(",", ":")).encode())
    if digest.hexdigest() not in {
        "a0254eced9c4329c2740fc4c996bda52d454929e38fc89b409f146767acc0d73",
        "2dcfc49bd91208ace893d95f1f815adb5e0ce9b2f52992ad3f1e09ef1daef003",
        "c50c48ee6f05c372d2496f6a009d21ed4ae636438e822384abbd9de2eaf629ff",
        "4dd3ecbf25f1e3fb374fb93f9746abb4fe1ed5d01ae6b3392ee1ed46b72e5f4e",
    }:
        return []
    if extras:
        return [d for d in items if view(d["metadata"])["name"] != worker]
    backend = deepcopy(api)
    template = view(view(backend["spec"])["template"])
    view(view(template["metadata"])["labels"]).pop("app")
    entries(view(template["spec"])["containers"]).pop()
    return [backend if d is api else d for d in items]


def _wishlist_split(
    items: Docs,
    ns: str,
    name: str,
    host: str,
    pin: str,
    svc_port: int,
    selector: dict[str, str],
    owners: Docs,
) -> bool:
    """Admit the reviewed wishlist backend + stateless frontend ingress split.

    The closed egress selector binds the backend ``wishlist`` Service.  The
    frontend Ingress is a stateless split on the same host and TLS
    that must never carry the public-web label at all: the closed replica
    selects Ingresses on that label, so any value could pull the frontend into
    the public entrance.  The exact 12-document set, both Services, both
    Ingresses and the backend Deployment are validated completely, so any
    mutation (including one to the frontend split) is rejected.
    """
    if sorted((plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items) != [
        ("ConfigMap", "wishlist-performance"),
        ("Deployment", name),
        ("Deployment", "wishlist-frontend"),
        ("Deployment", "wishlist-image-optimizer"),
        ("Ingress", name),
        ("Ingress", "wishlist-frontend"),
        ("NetworkPolicy", "wishlist-image-optimizer"),
        ("PersistentVolumeClaim", "wishlist-data"),
        ("Service", name),
        ("Service", "wishlist-frontend"),
        ("Service", "wishlist-image-optimizer"),
        ("ServiceAccount", name),
    ]:
        return False
    backend_service = {
        "selector": selector,
        "ports": [
            {"name": "http", "port": svc_port, "targetPort": "http"},
            {"name": "metrics", "port": 8001, "targetPort": "metrics"},
        ],
    }
    backend_services = [
        d for d in items if d["kind"] == "Service" and plain(view(d["metadata"])["name"]) == name
    ]
    if len(backend_services) != 1:
        return False
    svc = backend_services[0]
    if (
        svc["apiVersion"] != "v1"
        or svc["spec"] != backend_service
        or view(svc["metadata"]).get("annotations")
    ):
        return False
    frontend_services = [
        d
        for d in items
        if d["kind"] == "Service" and plain(view(d["metadata"])["name"]) == "wishlist-frontend"
    ]
    frontend_service = {
        "selector": {
            "app.kubernetes.io/name": "wishlist-frontend",
            "app.kubernetes.io/instance": name,
        },
        "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
    }
    if len(frontend_services) != 1 or (
        frontend_services[0]["apiVersion"] != "v1"
        or frontend_services[0]["spec"] != frontend_service
        or view(frontend_services[0]["metadata"]).get("annotations")
    ):
        return False
    if len(owners) != 2 or any(
        view(doc["metadata"]).get("namespace") != ns for doc in [*owners, *frontend_services]
    ):
        return False
    backend = next(d for d in owners if plain(view(d["metadata"])["name"]) == name)
    frontend = next(d for d in owners if plain(view(d["metadata"])["name"]) != name)
    api = "networking.k8s.io/v1"
    if backend["apiVersion"] != api or frontend["apiVersion"] != api:
        return False
    if view(backend["metadata"]).get("annotations") != {
        "cert-manager.io/cluster-issuer": "letsencrypt-http01"
    }:
        return False
    if view(view(backend["metadata"]).get("labels", {})).get(PUBLIC_WEB_LABEL) != "true":
        return False
    if view(frontend["metadata"]).get("annotations") != _FRONTEND_ROUTE:
        return False
    if PUBLIC_WEB_LABEL in view(view(frontend["metadata"]).get("labels", {})):
        return False
    backend_paths = [
        {
            "path": path,
            "pathType": "Prefix",
            "backend": {"service": {"name": name, "port": {"number": svc_port}}},
        }
        for path in (
            "/api",
            "/login",
            "/logout",
            "/media",
            "/docs",
            "/redoc",
            "/openapi.json",
        )
    ] + [
        {
            "path": "/",
            "pathType": "Exact",
            "backend": {"service": {"name": name, "port": {"number": svc_port}}},
        }
    ]
    frontend_paths = [
        {
            "path": "/",
            "pathType": "Prefix",
            "backend": {
                "service": {"name": "wishlist-frontend", "port": {"number": 80}},
            },
        }
    ]
    if backend["spec"] != {
        "ingressClassName": "traefik",
        "tls": [{"hosts": [host], "secretName": pin}],
        "rules": [{"host": host, "http": {"paths": backend_paths}}],
    }:
        return False
    if frontend["spec"] != {
        "ingressClassName": "traefik",
        "tls": [{"hosts": [host], "secretName": pin}],
        "rules": [{"host": host, "http": {"paths": frontend_paths}}],
    }:
        return False
    frontend_selector = frontend_service["selector"]
    targets = []
    for obj in items:
        if obj["kind"] != "Deployment":
            continue
        template = view(view(obj["spec"])["template"])
        labels = view(view(template["metadata"])["labels"])
        if all(labels.get(k) == v for k, v in view(frontend_selector).items()):
            targets.append(obj)
    if len(targets) != 1 or view(targets[0]["metadata"]).get("name") != "wishlist-frontend":
        return False
    pod = view(view(view(targets[0]["spec"])["template"])["spec"])
    containers = entries(pod["containers"])
    if (
        len(containers) != 1
        or pod.get("hostNetwork")
        or pod.get("automountServiceAccountToken") is not False
    ):
        return False
    container = view(containers[0])
    if container.get("command") != [
        "uvicorn",
        "app.frontend:app",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--no-access-log",
    ] or container.get("ports") != [{"name": "http", "containerPort": 8000}]:
        return False
    return _named_runtime(items, ns, name, selector, host, wiki=False)


if __name__ == "__main__":
    raise SystemExit(main())
