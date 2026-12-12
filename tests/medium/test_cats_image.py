"""Offline helm-template checks for the cats chart image pin."""

import shutil
import subprocess
import unittest
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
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
            document for document in yaml.safe_load_all(self.render()) if document is not None
        ]
        service_account = next(
            document for document in documents if document["kind"] == "ServiceAccount"
        )
        deployment = next(document for document in documents if document["kind"] == "Deployment")

        assert service_account["automountServiceAccountToken"] is False
        pod_spec = deployment["spec"]["template"]["spec"]
        assert pod_spec["serviceAccountName"] == service_account["metadata"]["name"]
        assert pod_spec["automountServiceAccountToken"] is False

    def test_readiness_uses_the_actual_service_target_port(self) -> None:
        """Probe wiring mirrors the Service target port.

        Readiness uses a tight 5-second period so a broken serving
        port drops the endpoint quickly; liveness restarts the pod when
        the same httpGet target stops serving, with a looser period to
        avoid restart storms on transient stalls.
        """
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
            assert docs["Deployment"]["spec"]["template"]["metadata"]["labels"] == selector
            port = service["ports"][0]["targetPort"]
            assert port == expected
            assert service["ports"] == [{"name": "http", "port": 80, "targetPort": expected}]
            assert c["ports"] == [{"containerPort": port}]
            assert c["readinessProbe"] == {
                "httpGet": {"path": "/", "port": port},
                "periodSeconds": 5,
                "timeoutSeconds": 2,
                "failureThreshold": 2,
            }
            assert c["livenessProbe"] == {
                "httpGet": {"path": "/", "port": port},
                "initialDelaySeconds": 15,
                "periodSeconds": 30,
                "timeoutSeconds": 3,
                "failureThreshold": 3,
            }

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
                    check=False,
                )
                assert result.returncode != 0
                assert b"targetPort" in result.stderr

    def test_empty_digest_preserves_explicit_tag_support(self) -> None:
        """Keep an explicit fallback tag when the digest is set empty."""
        manifest = self.render(
            "--set",
            "image.digest=",
            "--set",
            "image.fallback=alchemmist/cats:test-version",
        )
        assert "image: alchemmist/cats:test-version" in manifest


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered manifest value to its mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one rendered manifest value to its list."""
    return cast("list[object]", value)


def test_cats_asset_witness_requires_complete_fixed_peer_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Require every fixed peer answer to match the reviewed build pin."""
    import hashlib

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

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert args[-1] == "https://" + cats.HOST + path
        assert args[args.index("--resolve") + 1] == cats.HOST + ":443:192.0.2.1"
        assert args[args.index("--max-filesize") + 1] == str(len(body))
        assert not {"--location", "--insecure", "--cookie"} & set(args)
        return subprocess.CompletedProcess(args, next(codes), stdout=reply)

    monkeypatch.setattr(cats, "raw_command", run)
    assert cats.sample(ip="192.0.2.1") == {path: False}
    assert cats.sample(ip="192.0.2.1") == {path: True}


def test_cache_fixture_is_disposable_no_pull_and_not_a_listener_release() -> None:
    """Allow only disposable namespaces and pull-only cache pods."""
    import pytest

    from ci.quality.cats_cached_fixture import PIN, fixture

    with pytest.raises(ValueError, match="disposable namespace required"):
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
    hosts = {_g(_g(p["spec"])["nodeSelector"])["kubernetes.io/hostname"] for p in pods}
    assert hosts == {
        "socrat-0",
        "socrat-1",
        "socrat-3",
        "socrat-5",
    }
    for p in pods:
        s = _g(p["spec"])
        assert p["kind"] == "Pod"
        assert set(s) == {
            "containers",
            "nodeSelector",
            "restartPolicy",
            "automountServiceAccountToken",
            "enableServiceLinks",
            "serviceAccountName",
        }
        assert s["automountServiceAccountToken"] is False
        assert s["serviceAccountName"] == "cats"
        container = _g(_l(s["containers"])[0])
        assert container["image"] == PIN
        assert container["imagePullPolicy"] == "Never"


def test_cache_fixture_reports_malformed_owner_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed when the rendered owner skips the reviewed runtime shape."""
    from types import SimpleNamespace

    import pytest

    from ci.quality import cats_cached_fixture as cache

    monkeypatch.setattr(
        cache,
        "command",
        lambda *_: SimpleNamespace(
            stdout="kind: Deployment\nspec: {}\n---\nkind: ServiceAccount\n"
        ),
    )
    with pytest.raises(ValueError, match="unreviewed Cats runtime"):
        cache.fixture("cats-cache-proof-1234567890")


def test_fixture_preserves_only_the_reviewed_http_readiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Require every rendered pod to keep the exact reviewed readiness probe."""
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
    deployment = next(d for d in docs if d and d["kind"] == "Deployment")
    template = _g(_g(_g(deployment)["spec"])["template"])
    pod_spec = _g(template)["spec"]
    c = _g(_l(_g(pod_spec)["containers"])[0])
    probe = {
        "httpGet": {"path": "/", "port": 5173},
        "periodSeconds": 5,
        "timeoutSeconds": 2,
        "failureThreshold": 2,
    }
    assert c["readinessProbe"] == probe
    monkeypatch.setattr(
        cache,
        "command",
        lambda *_: SimpleNamespace(stdout=yaml.safe_dump_all(docs)),
    )
    for p in cache.fixture(ns)[2:]:
        pods_containers = _l(_g(_g(p)["spec"])["containers"])
        assert _g(pods_containers[0])["readinessProbe"] == probe
    _g(_g(c["readinessProbe"])["httpGet"])["port"] = 5174
    with pytest.raises(ValueError, match="unreviewed Cats runtime"):
        cache.fixture(ns)
    del c["readinessProbe"]
    with pytest.raises(ValueError, match="unreviewed Cats runtime"):
        cache.fixture(ns)


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__]))
