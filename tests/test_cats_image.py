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


def test_cats_asset_witness_requires_complete_fixed_peer_responses(monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from ci.quality import cats_route_witness as cats

    body = b"fixture\n"
    path = "/fixture.css"
    monkeypatch.setattr(
        cats, "BUILD", {path: ("text/css", len(body), hashlib.sha256(body).hexdigest())}
    )
    reply = body + b"\n200 text/css; charset=utf-8"
    assert cats.matches(path, reply)
    for bad in [
        reply.replace(b"200", b"302"),
        reply.replace(b"css", b"html"),
        reply.replace(body, b"fIXTURE\n"),
        reply[1:],
    ]:
        assert not cats.matches(path, bad)

    codes = iter((63, 0))

    def run(args, *, timeout, capture_output):
        assert (
            args[-1] == "https://" + cats.HOST + path
            and args[args.index("--resolve") + 1] == cats.HOST + ":443:192.0.2.1"
            and args[args.index("--max-filesize") + 1] == str(len(body))
        )
        assert not {"--location", "--insecure", "--cookie"} & set(args)
        return subprocess.CompletedProcess(args, next(codes), stdout=reply)

    monkeypatch.setattr(
        cats,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    assert cats.sample(ip="192.0.2.1") == {path: False}
    assert cats.sample(ip="192.0.2.1") == {path: True}


def test_cache_fixture_is_disposable_no_pull_and_not_a_listener_release():
    import pytest

    from ci.quality.cats_cached_fixture import PIN, fixture

    with pytest.raises(ValueError):
        fixture("cats")
    rows = fixture("cats-cache-proof-1234567890")
    policy, sa, *pods = rows
    assert policy["spec"] == {
        "podSelector": {},
        "policyTypes": ["Ingress", "Egress"],
        "ingress": [],
        "egress": [],
    }
    assert sa["automountServiceAccountToken"] is False
    assert {p["spec"]["nodeSelector"]["kubernetes.io/hostname"] for p in pods} == {
        "socrat-0",
        "socrat-1",
        "socrat-3",
        "socrat-5",
    }
    for p in pods:
        s = p["spec"]
        assert (
            p["kind"] == "Pod"
            and set(s)
            == {
                "containers",
                "nodeSelector",
                "restartPolicy",
                "automountServiceAccountToken",
                "enableServiceLinks",
                "serviceAccountName",
            }
            and s["automountServiceAccountToken"] is False
        )
        assert (
            s["serviceAccountName"] == "cats"
            and s["containers"][0]["image"] == PIN
            and s["containers"][0]["imagePullPolicy"] == "Never"
        )


def test_cache_fixture_reports_malformed_owner_shape(monkeypatch):
    from types import SimpleNamespace

    import pytest

    from ci.quality import cats_cached_fixture as cache

    monkeypatch.setattr(
        cache,
        "subprocess",
        SimpleNamespace(
            check_output=lambda *_: (
                b"kind: Deployment\nspec: {}\n---\nkind: ServiceAccount\n"
            )
        ),
    )
    with pytest.raises(ValueError, match="unreviewed Cats runtime"):
        cache.fixture("cats-cache-proof-1234567890")


def test_fixture_preserves_only_the_reviewed_http_readiness(monkeypatch):
    from types import SimpleNamespace

    import pytest

    from ci.quality import cats_cached_fixture as cache

    ns = "cats-cache-proof-1234567890"
    docs = list(
        yaml.safe_load_all(
            subprocess.check_output(
                [
                    "helm",
                    "template",
                    "cats",
                    str(ROOT / "charts/cats"),
                    "-n",
                    ns,
                    "-f",
                    str(ROOT / "deploy/cats/values.yaml"),
                ]
            )
        )
    )
    c = next(d for d in docs if d and d["kind"] == "Deployment")["spec"]["template"][
        "spec"
    ]["containers"][0]
    probe = {
        "httpGet": {"path": "/", "port": 5173},
        "periodSeconds": 5,
        "timeoutSeconds": 2,
        "failureThreshold": 2,
    }
    assert c["readinessProbe"] == probe
    monkeypatch.setattr(
        cache,
        "subprocess",
        SimpleNamespace(check_output=lambda *_: yaml.safe_dump_all(docs).encode()),
    )
    assert all(
        p["spec"]["containers"][0]["readinessProbe"] == probe
        for p in cache.fixture(ns)[2:]
    )
    c["readinessProbe"]["httpGet"]["port"] = 5174
    with pytest.raises(ValueError, match="unreviewed Cats runtime"):
        cache.fixture(ns)
    del c["readinessProbe"]
    with pytest.raises(ValueError, match="unreviewed Cats runtime"):
        cache.fixture(ns)


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__]))
