"""Guard the NL watch/RBAC boundary against undeclared rendered Ingress hosts."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from ci.quality.charts import ManifestLoader, argocd_targets, render
from ci.quality.public_web import CATALOG, ROOT, VALUES

REGISTRY = yaml.load(CATALOG.read_text(), Loader=ManifestLoader)
CAT = REGISTRY["hosts"]
WATCH = set(yaml.safe_load(VALUES.read_text())["watchNamespaces"])


HOME_ONLY = {
    ("mariadb", "phpmyadmin"): "mariadb.socrat.alchemmist.xyz",
    ("postgres", "pgadmin"): "pg.socrat.alchemmist.xyz",
    ("redis", "redisinsight"): "redis.socrat.alchemmist.xyz",
    ("tavrik", "tavrik"): "tavrik.antropophag.ru",
}


def fleet_http01(doc: dict) -> bool:
    """The infrastructure bridge admits only the exact solver prefix, never app HTTPS."""
    if doc["metadata"].get("name") != "entrance-fleet-challenge":
        return False
    assert doc["metadata"]["namespace"] == "traefik-edge"
    assert doc["metadata"]["annotations"] == {
        "traefik.ingress.kubernetes.io/router.entrypoints": "web"
    }
    hosts = sorted(
        {
            h
            for entries in CAT.values()
            for h, p in entries.items()
            if p["dns"] == "managed"
        }
        - {"alchemmist.xyz", "www.alchemmist.xyz", "monori.alchemmist.xyz"}
        | {"sync.socrat.alchemmist.xyz"}  # HTTP-01 only until browser cutover
    )
    assert doc["spec"] == {
        "ingressClassName": "traefik",
        "rules": [
            {
                "host": h,
                "http": {
                    "paths": [
                        {
                            "path": "/.well-known/acme-challenge/",
                            "pathType": "Prefix",
                            "backend": {
                                "service": {
                                    "name": "entrance-fleet-challenge",
                                    "port": {"number": 8080},
                                }
                            },
                        }
                    ]
                },
            }
            for h in hosts
        ],
    }
    return True


def check_ingress(doc: dict, fallback: str) -> None:
    """Reject unknown hosts, catch-all routes and unscoped TLS in catalog namespaces."""
    if doc.get("kind") != "Ingress":
        return
    if fleet_http01(doc):
        return
    ns = doc["metadata"].get("namespace", fallback)
    spec = doc["spec"]
    if ns not in CAT:
        # These explicitly approved routes exist only on HOME; never grant an NL watch.
        key = (ns, doc["metadata"].get("name"))
        assert ns not in WATCH and key in HOME_ONLY, ("undeclared ingress", key)
        allowed = {HOME_ONLY[key]}
    else:
        allowed = {
            host
            for host, p in CAT[ns].items()
            if p.get("route", "web") in {"web", "vpn-transit", "fixed-relay"}
        }
    assert "defaultBackend" not in spec and spec.get("rules"), (ns, doc["metadata"])
    for rule in spec["rules"]:
        assert rule.get("host") in allowed, (ns, rule.get("host"))
    for tls in spec.get("tls", []):
        assert tls.get("hosts") and set(tls["hosts"]) <= allowed, (ns, tls.get("hosts"))


def test_catalog_scope() -> None:
    """Retain separate VPN ownership, the external school zone and exact hostnames."""
    assert WATCH <= CAT.keys()
    for ns, hosts in CAT.items():
        for host, policy in hosts.items():
            assert re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
            assert set(policy) <= {"dns", "route", "tlsSourceName"}
            if "tlsSourceName" in policy:
                assert policy.get("route", "web") == "web"
                assert len(policy["tlsSourceName"]) <= 253 and all(
                    re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", label)
                    for label in policy["tlsSourceName"].split(".")
                )
            assert policy.get("route", "web") in {
                "web",
                "reserved",
                "vpn-transit",
                "fixed-relay",
            }
            assert policy["dns"] in {"static", "managed", "external"}
    assert CAT["traefik-edge"]["vpn.alchemmist.xyz"]["route"] == "vpn-transit"
    assert CAT["schoolbot"]["bot.sch1357.ru"]["dns"] == "external"
    assert not WATCH.intersection(
        {"postgres", "redis", "schoolbot", "rustfs", "netbird-pilot"}
    )


def test_effective_nl_discovery_scope() -> None:
    """Check production Helm overrides cannot widen the watch or namespace RBAC."""
    targets, _ = argocd_targets()
    nl_targets = [
        target for target in targets if target["chart"] == ROOT / "charts/traefik-edge"
    ]
    assert nl_targets
    for target in nl_targets:
        docs = render(target)
        assert docs is not None
        release = target["release"]
        approved = WATCH
        for kind in ("Role", "RoleBinding"):
            assert {
                d["metadata"]["namespace"]
                for d in docs
                if d["kind"] == kind and d["metadata"]["name"] == release
            } == approved
        (deployment,) = [
            d
            for d in docs
            if d["kind"] == "Deployment" and d["metadata"]["name"] == release
        ]
        (controller,) = [
            c
            for c in deployment["spec"]["template"]["spec"]["containers"]
            if c["name"] == "traefik"
        ]
        prefix = "--providers.kubernetesingress.namespaces="
        (scope,) = [
            arg.removeprefix(prefix)
            for arg in controller["args"]
            if arg.startswith(prefix)
        ]
        assert set(scope.split(",")) == approved


def _manifest_files(path: Path, *, recurse: bool) -> list[Path]:
    files = path.rglob("*") if recurse else path.iterdir()
    return sorted(
        f for f in files if f.is_file() and f.suffix in {".yaml", ".yml", ".json"}
    )


def test_recursive_ingress_scope(tmp_path: Path) -> None:
    """Nested manifests belong to recursive sources, not their shallow neighbors."""
    nested = tmp_path / "tenant"
    nested.mkdir()
    files = [nested / ("ui" + ext) for ext in (".yaml", ".yml", ".json")]
    for file in files:
        file.touch()
    assert _manifest_files(tmp_path, recurse=False) == []
    assert _manifest_files(tmp_path, recurse=True) == sorted(files)
    with pytest.raises(AssertionError):
        check_ingress(
            {
                "kind": "Ingress",
                "metadata": {"name": "phpmyadmin"},
                "spec": {"rules": [{"host": "other.socrat.alchemmist.xyz"}]},
            },
            "mariadb",
        )


def production_documents():
    """Inspect local Argo charts with their actual release names and production values."""
    targets, _ = argocd_targets()
    for target in targets:
        docs = render(target)
        assert docs is not None, target["id"]
        for doc in docs:
            yield doc, target["namespace"]
    for app in (ROOT / "deploy/argocd/apps").glob("*.yaml"):
        spec = yaml.safe_load(app.read_text())["spec"]
        for src in spec.get("sources", [spec.get("source", {})]):
            if not src.get("path"):
                continue
            path = ROOT / src["path"]
            if (path / "Chart.yaml").exists():
                continue
            if (path / "kustomization.yaml").is_file():
                rendered = subprocess.check_output(
                    ["kubectl", "kustomize", str(path)], text=True
                )
                for doc in yaml.safe_load_all(rendered):
                    assert doc["apiVersion"] and doc["kind"]
                    yield doc, spec["destination"]["namespace"]
                continue
            for file in _manifest_files(
                path, recurse=src.get("directory", {}).get("recurse") is True
            ):
                for doc in yaml.safe_load_all(file.read_text()):
                    if doc:
                        yield doc, spec["destination"]["namespace"]


POD_SPEC_PATH = {
    "Pod": (),
    "Deployment": ("template", "spec"),
    "ReplicaSet": ("template", "spec"),
    "ReplicationController": ("template", "spec"),
    "DaemonSet": ("template", "spec"),
    "StatefulSet": ("template", "spec"),
    "Job": ("template", "spec"),
    "CronJob": ("jobTemplate", "spec", "template", "spec"),
}


def check_issuer_dns(doc: dict, namespace: str) -> None:
    """Check actual Pod specs, not chart value names or unrelated ConfigMap strings."""
    kind = doc["kind"]
    if kind == "List":
        for item in doc["items"]:
            check_issuer_dns(item, namespace)
    if kind not in POD_SPEC_PATH:
        return
    spec = doc["spec"]
    for key in POD_SPEC_PATH[kind]:
        spec = spec[key]
    for alias in spec.get("hostAliases", []):
        for name in alias["hostnames"]:
            assert name.lower().rstrip(".") != "auth.socrat.alchemmist.xyz", (
                "pinned issuer",
                namespace,
                kind,
                doc["metadata"]["name"],
            )


def test_rendered_issuer_dns() -> None:
    """Catch template-only aliases even when the values registry is empty."""
    for doc, namespace in production_documents():
        check_issuer_dns(doc, namespace)


@pytest.mark.parametrize("kind", POD_SPEC_PATH)
def test_issuer_alias_rejected_in_pod_templates(kind: str) -> None:
    spec = {
        "hostAliases": [
            {"ip": "192.0.2.1", "hostnames": ["AUTH.socrat.alchemmist.xyz."]}
        ]
    }
    for key in reversed(POD_SPEC_PATH[kind]):
        spec = {key: spec}
    doc = {"kind": kind, "metadata": {"name": "fixture"}, "spec": spec}
    with pytest.raises(AssertionError, match="pinned issuer"):
        check_issuer_dns({"kind": "List", "items": [doc]}, "fixture")


def test_public_ingresses() -> None:
    for doc, namespace in production_documents():
        check_ingress(doc, namespace)


def test_public_https() -> None:
    expected = {
        host
        for hosts in CAT.values()
        for host, policy in hosts.items()
        if policy.get("route", "web") == "web"
    }
    expected.update(HOME_ONLY.values())
    routes = set()
    certificates = set()
    errors = []
    for doc, namespace in production_documents():
        if doc["kind"] != "Ingress":
            continue
        spec = doc["spec"]
        annotations = doc["metadata"].get("annotations", {})
        if fleet_http01(doc):
            continue
        # ACME presentation is intentionally plain HTTP. It is not HTTPS coverage;
        # admit only this complete path, owner, backend and entrypoint contract.
        challenges = {
            "entrance-monori-challenge": ("monori", "monori.alchemmist.xyz"),
            "entrance-blog-apex-challenge": ("blog", "alchemmist.xyz"),
            "entrance-blog-www-challenge": ("blog", "www.alchemmist.xyz"),
        }
        bridge = doc["metadata"]["name"]
        if bridge in challenges:
            owner, challenge_host = challenges[bridge]
            assert doc["metadata"]["namespace"] == owner
            assert annotations == {
                "traefik.ingress.kubernetes.io/router.entrypoints": "web"
            }
            assert spec == {
                "ingressClassName": "traefik",
                "rules": [
                    {
                        "host": challenge_host,
                        "http": {
                            "paths": [
                                {
                                    "path": "/.well-known/acme-challenge/",
                                    "pathType": "Prefix",
                                    "backend": {
                                        "service": {
                                            "name": bridge,
                                            "port": {"number": 8080},
                                        }
                                    },
                                }
                            ]
                        },
                    }
                ],
            }
            continue
        secured = {
            host
            for tls in spec.get("tls", [])
            if tls.get("secretName")
            for host in tls.get("hosts", [])
        }
        certificates.update(secured)
        shared_tls = (
            annotations.get("traefik.ingress.kubernetes.io/router.tls") == "true"
            and annotations.get("traefik.ingress.kubernetes.io/router.entrypoints")
            == "websecure"
        )
        for rule in spec.get("rules", []):
            host = rule.get("host")
            if host:
                routes.add(host)
                if host not in secured and not shared_tls:
                    errors.append(
                        f"{namespace}/{doc['metadata']['name']}: {host} lacks explicit HTTPS routing"
                    )
    # Argo CD is an upstream chart, not part of the local Helm render set.
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/argo-cd.yaml").read_text())
    source = next(s for s in app["spec"]["sources"] if s.get("chart") == "argo-cd")
    (path,) = source["helm"]["valueFiles"]
    ingress = yaml.safe_load((ROOT / path.removeprefix("$values/")).read_text())[
        "server"
    ]["ingress"]
    if ingress["enabled"] and ingress.get("tls") is True:
        routes.add(ingress["hostname"])
        certificates.add(ingress["hostname"])
    errors.extend(f"{host}: no HTTPS route" for host in sorted(expected - routes))
    errors.extend(
        f"{host}: no TLS certificate reference"
        for host in sorted((expected | routes) - certificates)
    )
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("host", ["*.alchemmist.xyz", "private.alchemmist.xyz", None])
def test_unlisted_hosts_fail(host: str | None) -> None:
    """A namespace watch is not permission to serve arbitrary names."""
    with pytest.raises(AssertionError):
        check_ingress(
            {"kind": "Ingress", "metadata": {}, "spec": {"rules": [{"host": host}]}},
            "blog",
        )


def test_unknown_namespace_fails() -> None:
    """A renamed or new namespace must not silently bypass host validation."""
    with pytest.raises(AssertionError, match="undeclared ingress"):
        check_ingress(
            {
                "kind": "Ingress",
                "metadata": {},
                "spec": {"rules": [{"host": "alchemmist.xyz"}]},
            },
            "blog-extra",
        )
