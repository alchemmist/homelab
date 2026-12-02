"""Exercise the candidate against the actual Authentik chart without submitting an order."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = ROOT / "deploy/public-web/monori-issuer-check/native-candidate"


def rendered(*extra):
    out = subprocess.check_output(
        [
            "helm",
            "template",
            "authentik",
            "charts/authentik",
            "-n",
            "identity",
            "-f",
            "deploy/platform/authentik/values.yaml",
            *extra,
        ],
        cwd=ROOT,
    )
    rows = [r for r in yaml.safe_load_all(out) if r]
    result = {
        (
            r["apiVersion"],
            r["kind"],
            r["metadata"].get("namespace"),
            r["metadata"]["name"],
        ): r
        for r in rows
    }
    assert len(result) == len(rows)
    return result


def test_extra_mount_changes_only_worker_and_preserves_every_other_object():
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/authentik.yaml").read_text())
    assert app["spec"]["source"]["helm"] == {
        "releaseName": "authentik",
        "valueFiles": ["../../deploy/platform/authentik/values.yaml"],
    }
    original = rendered()
    modified = rendered("-f", CANDIDATE / "worker-values.yaml")
    assert original.keys() == modified.keys()
    (worker,) = [
        r
        for r in modified.values()
        if r["kind"] == "Deployment" and r["metadata"]["name"] == "authentik-worker"
    ]
    spec = worker["spec"]["template"]["spec"]
    (container,) = [c for c in spec["containers"] if c["name"] == "worker"]
    assert spec["securityContext"]["fsGroup"] == 1000
    (volume,) = [v for v in spec["volumes"] if v["name"] == "native-serving-pair"]
    (mount,) = [
        v for v in container["volumeMounts"] if v["name"] == "native-serving-pair"
    ]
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
    spec["volumes"].remove(volume)
    container["volumeMounts"].remove(mount)
    assert original == modified


def test_candidate_requests_a_separate_rotating_serving_key_only():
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
