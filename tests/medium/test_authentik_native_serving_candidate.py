"""Exercise the candidate against the actual Authentik chart without submitting an order."""

import subprocess
import tomllib
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = ROOT / "deploy/public-web/monori-issuer-check/native-candidate"


def rendered(*extra: str | Path) -> dict[tuple[object, ...], dict[str, object]]:
    """Render the Authentik chart once per candidate overlay, keyed by identity."""
    out = subprocess.check_output(
        [
            "helm",
            "template",
            "authentik",
            "charts/authentik",
            "-n",
            "identity",
            "-f",
            "deploy/platform/postgres-platform/database-access.yaml",
            "-f",
            "deploy/platform/authentik/values.yaml",
            *extra,
        ],
        cwd=ROOT,
    )
    rows = [cast("dict[str, object]", r) for r in yaml.safe_load_all(out) if r]
    result: dict[tuple[object, ...], dict[str, object]] = {}
    for row in rows:
        meta = cast("dict[str, object]", row["metadata"])
        result[(row["apiVersion"], row["kind"], meta.get("namespace"), meta["name"])] = row
    assert len(result) == len(rows)
    return result


def test_extra_mount_changes_only_worker_and_preserves_every_other_object() -> None:
    stack = tomllib.loads((ROOT / "kosm.toml").read_text())
    authentik = stack["authentik"]
    assert "chart" not in authentik
    assert "values_files" not in authentik
    assert authentik["database"]["connection"] == "pg-critical"
    assert (
        stack["connections"]["pg-critical"]["host"] == "pg-critical-rw.postgres.svc.cluster.local"
    )
    assert {
        "name": "authentik-pgadmin-groups",
        "file": "deploy/platform/authentik/blueprints/pgadmin-groups.yaml",
    } in authentik["extensions"]["blueprints"]
    original = rendered()
    modified = rendered("-f", CANDIDATE / "worker-values.yaml")
    assert original.keys() == modified.keys()
    (worker,) = [
        r
        for r in modified.values()
        if r["kind"] == "Deployment"
        and cast("dict[str, object]", r["metadata"])["name"] == "authentik-worker"
    ]
    template = cast("dict[str, object]", cast("dict[str, object]", worker["spec"])["template"])
    spec = cast("dict[str, object]", template["spec"])
    containers = cast("list[dict[str, object]]", spec["containers"])
    (container,) = [c for c in containers if c["name"] == "worker"]
    fs_group = 1000
    security = cast("dict[str, object]", spec["securityContext"])
    assert security["fsGroup"] == fs_group
    volumes = cast("list[dict[str, object]]", spec["volumes"])
    (volume,) = [v for v in volumes if v["name"] == "native-serving-pair"]
    mounts = cast("list[dict[str, object]]", container["volumeMounts"])
    (mount,) = [v for v in mounts if v["name"] == "native-serving-pair"]
    assert mount == {
        "name": "native-serving-pair",
        "mountPath": "/certs/authentik-native-serving",
        "readOnly": True,
    }
    assert volume == {
        "name": "native-serving-pair",
        "secret": {
            "secretName": "authentik-native-serving-tls",
            "defaultMode": 0o440,
            "items": [{"key": k, "path": k} for k in ("tls.crt", "tls.key")],
        },
    }
    volumes.remove(volume)
    mounts.remove(mount)
    assert original == modified


def test_candidate_requests_a_separate_rotating_serving_key_only() -> None:
    cert = yaml.safe_load((CANDIDATE / "certificate.yaml").read_text())
    assert cert == {
        "apiVersion": "cert-manager.io/v1",
        "kind": "Certificate",
        "metadata": {"name": "authentik-native-serving", "namespace": "identity"},
        "spec": {
            "secretName": "authentik-native-serving-tls",
            "dnsNames": ["auth.socrat.alchemmist.xyz"],
            "issuerRef": {
                "group": "cert-manager.io",
                "kind": "ClusterIssuer",
                "name": "letsencrypt-http01",
            },
            "privateKey": {
                "algorithm": "ECDSA",
                "size": 256,
                "rotationPolicy": "Always",
            },
            "usages": ["digital signature", "server auth"],
        },
    }


def test_ingress_prefers_node_local_authentik_with_cluster_fallback() -> None:
    """Keep remote Ready endpoints eligible when the local server disappears."""
    service = rendered()[("v1", "Service", "identity", "authentik-server")]
    spec = cast("dict[str, object]", service["spec"])
    metadata = cast("dict[str, object]", service["metadata"])
    annotations = cast("dict[str, str]", metadata["annotations"])
    assert annotations["traefik.ingress.kubernetes.io/service.nativelb"] == "true"
    assert spec["trafficDistribution"] == "PreferSameNode"
    assert spec.get("internalTrafficPolicy", "Cluster") == "Cluster"
