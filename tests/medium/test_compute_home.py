"""Verify the complete rendered HOME-only machine admission contract."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path("deploy/platform/socrat-compute-api")


def test_compute_home_passthrough() -> None:
    """Keep the bearer inside TLS and restrict ingress to the HOME proxy pair."""
    docs = list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(ROOT)])))
    (route,) = [doc["spec"] for doc in docs if doc["kind"] == "IngressRouteTCP"]
    assert route == {
        "entryPoints": ["sharedweb"],
        "tls": {"passthrough": True},
        "routes": [
            {
                "match": "HostSNI(`compute.socrat.alchemmist.xyz`)",
                "middlewares": [{"name": "compute-home-limit"}],
                "services": [{"name": "compute-gateway", "port": 443, "nativeLB": True}],
            }
        ],
    }
    (limit,) = [d for d in docs if d["kind"] == "MiddlewareTCP"]
    assert limit["metadata"]["name"] == "compute-home-limit"
    assert limit["spec"] == {"inFlightConn": {"amount": 16}}
    assert not any(d["kind"] in {"Ingress", "IngressRoute", "Secret"} for d in docs)
    (service,) = [d for d in docs if d["kind"] == "Service"]
    assert service["metadata"]["name"] == "compute-gateway"
    assert service["spec"] == {
        "type": "ClusterIP",
        "selector": {"app": "socrat-compute-api"},
        "ports": [{"name": "https", "protocol": "TCP", "port": 443, "targetPort": 8443}],
    }
    policies = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}
    assert set(policies) == {"private", "compute-home"}
    assert policies["private"] == {"podSelector": {}, "policyTypes": ["Ingress"]}
    allowed = policies["compute-home"]
    assert allowed["podSelector"] == {"matchLabels": service["spec"]["selector"]}
    (rule,) = allowed["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8443}]
    (peer,) = rule["from"]
    assert peer["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "kube-system"
    }
    assert peer["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/instance": "traefik-kube-system",
        "app.kubernetes.io/name": "traefik",
    }
    (cert,) = [d["spec"] for d in docs if d["kind"] == "Certificate"]
    assert cert["dnsNames"] == ["compute.socrat.alchemmist.xyz"]
    assert cert["secretName"] == "compute-public-tls"
    (pod,) = [d["spec"]["template"]["spec"] for d in docs if d["kind"] == "Deployment"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["gateway-tls"]["secret"]["secretName"] == cert["secretName"]
