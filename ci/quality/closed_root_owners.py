"""Compile narrowly reviewed root HTTP admissions from the owner's complete Argo render.

Reviewed document counts (one constant per owner render) pin the admission
set: any drift changes that set. Each ROOTS entry fixes the namespace,
resource name, approved host, pin, Service port, upstream port and target
Pod selector; the table is reviewed, and a new label cannot add entries.
"""

import argparse
import hashlib
import json
import subprocess
from typing import Final, cast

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
WISHLIST_DOCUMENT_COUNT = 12
WISHLIST_FRONTEND_MIN_REPLICAS = 2
WISHLIST_BACKEND_PATHS: Final = (
    "/api",
    "/login",
    "/logout",
    "/media",
    "/docs",
    "/redoc",
    "/openapi.json",
)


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
    * wishlist publishes through two reviewed Ingresses: the API backend
      keeps the exact reviewed prefix set plus the exact root, and the
      stateless frontend Deployment is the only catch-all. The frontend is
      digest-pinned to the same reviewed image as the backend, mounts no
      persistent volume, mounts no service-account token and never runs
      privileged; its exact document count is an admission-set guard, and
      lowering the frontend replica count below the reviewed HA floor fails
      the admission.
    """
    ns, name, host, pin, svc_port, target_port, selector = ROOTS[owner]
    wiki = owner == "wiki-runtime"
    if view(view(catalog["hosts"]).get(ns, {})).get(host) != {
        "dns": "managed",
        "tlsSourceName": pin,
    }:
        return False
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
            ): "4430a4c9ff1d1c7d34c0a98c9b643f6b65d279536058a6a48232203b0b7463d5",
            (
                "Deployment",
                name,
            ): "a5368ef5565848ea7879f09381b4908f24984e80d6e5c78139fdafb256409336",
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
    if owner == "wishlist":
        return _wishlist_render_is_admitted(items, ns, name, host, pin, selector)
    if owner == "blog" and sorted(
        (plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items
    ) != [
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
        len(owners) != 1
        or len(services) != 1
        or any(
            d["kind"] in {"IngressRoute", "HTTPRoute", "IngressRouteTCP", "TLSRoute"} for d in items
        )
    ):
        return False
    ing, svc = owners[0], services[0]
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
    port = {"name": "http"} if wiki else {"number": svc_port}
    source_hosts = ["alchemmist.xyz", host] if owner == "blog" else [host]
    return (
        ing["apiVersion"] == "networking.k8s.io/v1"
        and svc["apiVersion"] == "v1"
        and view(view(ing["metadata"]).get("labels", {})).get("homelab.alchemmist.xyz/public-web")
        == "true"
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
            == "c02c3da3bc5294469eefcbe35c4e9335b69efbcdcbaaa52a97a4922d9dd412f4"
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


def _wishlist_render_is_admitted(
    items: Docs,
    ns: str,
    name: str,
    host: str,
    pin: str,
    selector: dict[str, str],
) -> bool:
    """Admit only the complete reviewed stateless-frontend Wishlist render."""
    frontend = name + "-frontend"
    keys = [(plain(d["kind"]), plain(view(d["metadata"])["name"])) for d in items]
    if len(keys) != WISHLIST_DOCUMENT_COUNT or sorted(keys) != [
        ("ConfigMap", name + "-performance"),
        ("Deployment", name),
        ("Deployment", frontend),
        ("Deployment", name + "-image-optimizer"),
        ("Ingress", name),
        ("Ingress", frontend),
        ("NetworkPolicy", name + "-image-optimizer"),
        ("PersistentVolumeClaim", name + "-data"),
        ("Service", name),
        ("Service", frontend),
        ("Service", name + "-image-optimizer"),
        ("ServiceAccount", name),
    ]:
        return False
    if any(
        d["kind"] in {"IngressRoute", "HTTPRoute", "IngressRouteTCP", "TLSRoute"} for d in items
    ):
        return False
    by_key = dict(zip(keys, items, strict=True))
    ing = by_key[("Ingress", name)]
    front_ing = by_key[("Ingress", frontend)]
    backend_paths = [
        {
            "path": path,
            "pathType": "Prefix",
            "backend": {"service": {"name": name, "port": {"number": 80}}},
        }
        for path in WISHLIST_BACKEND_PATHS
    ] + [
        {
            "path": "/",
            "pathType": "Exact",
            "backend": {"service": {"name": name, "port": {"number": 80}}},
        }
    ]
    if (
        view(ing["metadata"])
        != {
            "name": name,
            "namespace": ns,
            "labels": {"homelab.alchemmist.xyz/public-web": "true"},
            "annotations": {"cert-manager.io/cluster-issuer": "letsencrypt-http01"},
        }
        or view(front_ing["metadata"])
        != {
            "name": frontend,
            "namespace": ns,
            "annotations": {"traefik.ingress.kubernetes.io/router.priority": "1"},
        }
        or view(ing["spec"])
        != {
            "ingressClassName": "traefik",
            "tls": [{"hosts": [host], "secretName": pin}],
            "rules": [{"host": host, "http": {"paths": backend_paths}}],
        }
        or view(front_ing["spec"])
        != {
            "ingressClassName": "traefik",
            "tls": [{"hosts": [host], "secretName": pin}],
            "rules": [
                {
                    "host": host,
                    "http": {
                        "paths": [
                            {
                                "path": "/",
                                "pathType": "Prefix",
                                "backend": {"service": {"name": frontend, "port": {"number": 80}}},
                            }
                        ]
                    },
                }
            ],
        }
    ):
        return False
    svc = by_key[("Service", name)]
    front_svc = by_key[("Service", frontend)]
    if (
        view(svc["metadata"]).get("annotations") is not None
        or view(svc["spec"])
        != {
            "selector": selector,
            "ports": [
                {"name": "http", "port": 80, "targetPort": "http"},
                {"name": "metrics", "port": 8001, "targetPort": "metrics"},
            ],
        }
        or view(front_svc["spec"])
        != {
            "selector": {"app.kubernetes.io/instance": name, "app.kubernetes.io/name": frontend},
            "ports": [{"name": "http", "port": 80, "targetPort": "http"}],
        }
    ):
        return False
    if not _named_runtime(items, ns, name, selector, host, wiki=False):
        return False
    front = by_key[("Deployment", frontend)]
    template = view(view(front["spec"])["template"])
    spec = view(template["metadata"])
    pod = view(view(template)["spec"])
    containers = [view(c) for c in entries(pod["containers"])]
    backend_template = view(view(by_key[("Deployment", name)]["spec"])["template"])
    backend_pod = view(view(backend_template)["spec"])
    backend_image = view(entries(view(backend_pod)["containers"])[0])["image"]
    return (
        spec["labels"] == {"app.kubernetes.io/instance": name, "app.kubernetes.io/name": frontend}
        and cast("int", view(view(front["spec"])).get("replicas", 1))
        >= WISHLIST_FRONTEND_MIN_REPLICAS
        and pod.get("automountServiceAccountToken") is False
        and not pod.get("hostNetwork")
        and len(containers) == 1
        and containers[0]["name"] == "frontend"
        and containers[0].get("ports") == [{"name": "http", "containerPort": 8000}]
        and containers[0].get("image") == backend_image
        and containers[0].get("securityContext")
        == {
            "runAsNonRoot": True,
            "runAsUser": 65532,
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        }
        and view(containers[0].get("readinessProbe", {})).get("httpGet")
        == {"path": "/static/app.js", "port": "http"}
        and all(
            "persistentVolumeClaim" not in view(v) and "hostPath" not in view(v)
            for v in entries(pod.get("volumes", []))
        )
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


if __name__ == "__main__":
    raise SystemExit(main())
