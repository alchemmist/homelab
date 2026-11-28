"""Offline helm-template checks for the cats chart image pin."""

import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PINNED_CATS_IMAGE = (
    "image: harbor.socrat.alchemmist.xyz/homelab/cats@sha256:"
    "af42b0edabcbbfa0541b6ee427ec8ba649ea7aa72429f7245f95c8dbfdb61a18"
)


@unittest.skipUnless(shutil.which("helm"), "helm is required")
class CatsImageTest(unittest.TestCase):
    """Verify the cats chart image pin and pull policy."""

    def render(self, *args: str) -> str:
        """Render the cats chart, forwarding extra helm arguments."""
        return subprocess.check_output(
            ["helm", "template", "cats", str(ROOT / "charts/cats"), *args],
            text=True,
        )

    def test_default_image_is_immutable_and_cacheable(self) -> None:
        """Require the digest pin, IfNotPresent, and no floating latest tag."""
        manifest = self.render()
        assert PINNED_CATS_IMAGE in manifest
        assert "imagePullPolicy: IfNotPresent" in manifest
        assert "image: alchemmist/cats:latest" not in manifest

    def test_workload_uses_a_tokenless_dedicated_service_account(self) -> None:
        """Avoid the default identity and disable unnecessary API credentials."""
        documents = [
            document
            for document in yaml.safe_load_all(self.render())
            if document is not None
        ]
        service_account = next(
            document for document in documents if document["kind"] == "ServiceAccount"
        )
        deployment = next(
            document for document in documents if document["kind"] == "Deployment"
        )

        assert service_account["automountServiceAccountToken"] is False
        pod_spec = deployment["spec"]["template"]["spec"]
        assert pod_spec["serviceAccountName"] == service_account["metadata"]["name"]
        assert pod_spec["automountServiceAccountToken"] is False

    def test_readiness_uses_the_actual_service_target_port(self) -> None:
        for args, expected in (
            ((), 5173),
            (("-f", str(ROOT / "deploy/cats/values.yaml")), 5173),
            (("--set", "service.targetPort=8081"), 8081),
        ):
            documents = [d for d in yaml.safe_load_all(self.render(*args)) if d]
            docs = {d["kind"]: d for d in documents}
            assert len(docs) == len(documents)
            (c,) = docs["Deployment"]["spec"]["template"]["spec"]["containers"]
            service = docs["Service"]["spec"]
            assert service.get("publishNotReadyAddresses", False) is False
            selector = {
                "app.kubernetes.io/name": "cats",
                "app.kubernetes.io/instance": "cats",
            }
            assert service["selector"] == selector
            assert (
                docs["Deployment"]["spec"]["template"]["metadata"]["labels"] == selector
            )
            port = service["ports"][0]["targetPort"]
            assert port == expected
            assert service["ports"] == [
                {"name": "http", "port": 80, "targetPort": expected}
            ]
            assert c["ports"] == [{"containerPort": port}]
            assert c["readinessProbe"] == {
                "httpGet": {"path": "/", "port": port},
                "periodSeconds": 5,
                "timeoutSeconds": 2,
                "failureThreshold": 2,
            }
            assert "livenessProbe" not in c

    def test_invalid_application_port_fails_rendering(self) -> None:
        for flag, value in (
            ("--set-string", "http"),
            ("--set-string", "5173"),
            ("--set", "0"),
            ("--set", "65536"),
            ("--set", "true"),
        ):
            with self.subTest(flag=flag, value=value):
                result = subprocess.run(
                    [
                        "helm",
                        "template",
                        "cats",
                        str(ROOT / "charts/cats"),
                        flag,
                        "service.targetPort=" + value,
                    ],
                    capture_output=True,
                )
                assert result.returncode and b"targetPort" in result.stderr

    def test_empty_digest_preserves_explicit_tag_support(self) -> None:
        """Keep an explicit fallback tag when the digest is set empty."""
        manifest = self.render(
            "--set",
            "image.digest=",
            "--set",
            "image.fallback=alchemmist/cats:test-version",
        )
        assert "image: alchemmist/cats:test-version" in manifest


if __name__ == "__main__":
    unittest.main()
