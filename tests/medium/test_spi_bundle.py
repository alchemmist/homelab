"""Offline source/Helm invariants for the full-service extraction; no live calls."""

import json
import subprocess
import unittest
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _g(payload: object) -> "dict[str, object]":
    """Narrow one rendered manifest fragment to a mapping."""
    if not isinstance(payload, dict):
        failure = f"expected a mapping, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("dict[str, object]", payload)


def _l(payload: object) -> "list[object]":
    """Narrow one rendered manifest fragment to a list."""
    if not isinstance(payload, list):
        failure = f"expected a list, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("list[object]", payload)


def _pod_spec(doc: "dict[str, object]") -> "dict[str, object]":
    """Return the pod spec block of one rendered workload manifest."""
    template = _g(_g(doc["spec"])["template"])
    return _g(template["spec"])


class FullServiceBundleTests(unittest.TestCase):
    """Render the SPI full-service bundle chart for inspection."""

    def render(self, *, bundled: bool = False) -> "dict[tuple[str, str, str], dict[str, object]]":
        """Render the bundle chart either full-service or split into subsidiaries."""
        args = [
            "helm",
            "template",
            "spi-triage",
            str(ROOT / "charts/spi-triage"),
            "-n",
            "automation",
            "-f",
            str(ROOT / "deploy/spi-triage/values.yaml"),
            "--set",
            "bundleEnabled=false",
            "--set",
            "queueUI.oidc.enabled=false",
            "--set",
            "graphs.enabled=false",
        ]
        if bundled:
            args += [
                "--set",
                "bundleEnabled=true",
                "--set",
                "image.tag=" + "b" * 40,
                "--set",
                "image.digest=sha256:" + "a" * 64,
            ]
        documents = [
            cast("dict[str, object]", item)
            for item in yaml.safe_load_all(subprocess.check_output(args, timeout=60))
            if isinstance(item, dict)
        ]
        return {
            (
                str(doc["kind"]),
                str(_g(doc["metadata"]).get("namespace", "automation")),
                str(_g(doc["metadata"])["name"]),
            ): doc
            for doc in documents
        }

    def test_worker_api_egress_matches_reviewed_kubernetes_backends(self) -> None:
        """Keep the Service VIP and all four reviewed post-DNAT addresses distinct."""
        policy = self.render(bundled=True)["NetworkPolicy", "automation", "spi-triage"]
        rules = [_g(rule) for rule in _l(_g(policy["spec"])["egress"])]
        api_port = 6443
        assert [
            rule
            for rule in rules
            if any(_g(port)["port"] == api_port for port in _l(rule["ports"]))
        ] == [
            {
                "to": [
                    {"ipBlock": {"cidr": "10.250.0.1/32"}},
                    {"ipBlock": {"cidr": "10.250.0.3/32"}},
                    {"ipBlock": {"cidr": "10.250.0.41/32"}},
                    {"ipBlock": {"cidr": "192.168.0.23/32"}},
                ],
                "ports": [{"port": api_port}],
            }
        ]
        assert {
            "to": [{"ipBlock": {"cidr": "10.43.0.1/32"}}],
            "ports": [{"port": 443}],
        } in rules

    def test_same_release_image_for_backend_frontend_and_scoped_broker(self) -> None:
        docs = self.render(bundled=True)
        image = "harbor.socrat.alchemmist.xyz/homelab/spi-triage@sha256:" + "a" * 64
        for name in ("spi-triage", "spi-queue-ui"):
            pod = _pod_spec(docs["Deployment", "automation", name])
            assert _g(_l(pod["containers"])[0])["image"] == image
            assert not any(_g(v)["name"] in ("code", "ui") for v in _l(pod["volumes"]))
        broker = docs["CronJob", "pr-agent", "spi-github-broker"]
        job_template = _g(_g(broker["spec"])["jobTemplate"])
        pod = _g(_g(_g(job_template["spec"])["template"])["spec"])
        assert _g(_l(pod["containers"])[0])["image"] == image
        assert "volumes" not in pod
        assert ("ConfigMap", "automation", "spi-triage-code") not in docs
        assert ("ConfigMap", "pr-agent", "spi-github-broker-code") not in docs
        assert ("ConfigMap", "automation", "spi-queue-ui") not in docs

    def test_queue_identity_is_not_replaced_or_exposed_to_web(self) -> None:
        docs = self.render(bundled=True)
        dep = docs["Deployment", "automation", "spi-triage"]
        assert _g(dep["spec"])["replicas"] == 1
        assert _g(dep["spec"])["strategy"] == {"type": "Recreate"}
        pod = _pod_spec(dep)
        assert {
            "name": "data",
            "persistentVolumeClaim": {"claimName": "spi-triage-socrat5"},
        } in list(_l(pod["volumes"]))
        frontend = _pod_spec(docs["Deployment", "automation", "spi-queue-ui"])
        assert not frontend["automountServiceAccountToken"]
        assert "envFrom" not in _g(_l(frontend["containers"])[0])
        assert frontend["volumes"] == [
            {
                "name": "queue-control",
                "secret": {"secretName": "spi-queue-control", "defaultMode": 288},
            }
        ]
        pvc = docs["PersistentVolumeClaim", "automation", "spi-triage-data"]
        sync_options = str(
            _g(_g(pvc["metadata"])["annotations"])["argocd.argoproj.io/sync-options"]
        )
        assert "Delete=false" in sync_options

    def test_bundle_does_not_change_resources_credentials_fences_or_quotas(
        self,
    ) -> None:
        legacy = self.render()
        bundled = self.render(bundled=True)
        a = _l(_pod_spec(legacy["Deployment", "automation", "spi-triage"])["containers"])[0]
        b = _l(_pod_spec(bundled["Deployment", "automation", "spi-triage"])["containers"])[0]
        for field in (
            "env",
            "envFrom",
            "resources",
            "securityContext",
            "command",
            "readinessProbe",
            "livenessProbe",
        ):
            assert _g(a)[field] == _g(b)[field], field
        for kind in (
            "PersistentVolumeClaim",
            "Service",
            "NetworkPolicy",
            "ServiceAccount",
            "Role",
            "RoleBinding",
        ):
            assert {k: v for k, v in legacy.items() if k[0] == kind} == {
                k: v for k, v in bundled.items() if k[0] == kind
            }

    def test_legacy_code_is_frozen_and_no_second_argo_publisher_exists(self) -> None:
        import hashlib

        manifest = cast(
            "dict[str, object]",
            json.loads((ROOT / "charts/spi-triage/LEGACY-SOURCE-MANIFEST.json").read_text()),
        )
        for name, digest in cast("dict[str, str]", manifest["backend_sha256"]).items():
            assert (
                hashlib.sha256((ROOT / "charts/spi-triage/files" / name).read_bytes()).hexdigest()
                == digest
            ), name
        assert not (ROOT / "deploy/argocd/apps/spi-queue-ui.yaml").exists()
        app = cast(
            "dict[str, object]",
            yaml.safe_load((ROOT / "deploy/argocd/apps/spi-triage.yaml").read_text()),
        )
        spec = _g(app["spec"])
        source = _g(spec["source"])
        helm = _g(source["helm"])
        assert helm["parameters"] == []
        assert helm["valueFiles"] == [
            "../../deploy/spi-triage/values.yaml",
        ]
        assert spec["project"] == "default"


if __name__ == "__main__":
    unittest.main()
