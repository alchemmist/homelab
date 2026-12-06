"""Offline opt-in/rollback and namespace AND pod boundary checks."""

import pathlib
import subprocess
import unittest
from typing import cast

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]

WRITER_SECRET_DEFAULT_MODE = 0o440
HELM_TEMPLATE_TIMEOUT = 60


def render(chart: str, *values: str) -> "list[dict[str, object]]":
    """Render one chart with values and return typing-friendly manifests."""
    cmd = ["helm", "template", "test", str(ROOT / "charts" / chart)]
    for value in values:
        cmd += ["--set", value]
    return [
        cast("dict[str, object]", doc)
        for doc in yaml.safe_load_all(
            subprocess.check_output(cmd, text=True, timeout=HELM_TEMPLATE_TIMEOUT)
        )
        if isinstance(doc, dict)
    ]


def resource(docs: "list[dict[str, object]]", kind: str, name: str) -> "dict[str, object]":
    """Select one rendered manifest by kind and metadata name."""
    return next(
        d
        for d in docs
        if d and d["kind"] == kind and cast("dict[str, object]", d["metadata"])["name"] == name
    )


def _pod_spec(docs: "list[dict[str, object]]", name: str) -> "dict[str, object]":
    """Return the pod spec of one rendered Deployment manifest."""
    template = _g(_g(resource(docs, "Deployment", name)["spec"])["template"])
    return _g(template["spec"])


def _metadata(doc: "dict[str, object]") -> "dict[str, object]":
    """Narrow a manifest metadata block to a mapping."""
    return cast("dict[str, object]", doc["metadata"])


def _g(payload: object) -> "dict[str, object]":
    """Narrow a manifest fragment to a mapping."""
    if not isinstance(payload, dict):
        failure = f"expected a mapping, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("dict[str, object]", payload)


def _l(payload: object) -> "list[object]":
    """Narrow a manifest fragment to a list."""
    if not isinstance(payload, list):
        failure = f"expected a list, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("list[object]", payload)


class Chart(unittest.TestCase):
    """Render SPI and RustFS charts without a cluster."""

    def test_default_no_new_secret_write_unchanged(self) -> None:
        """Keep the default triage pod on the legacy backend without an S3 volume."""
        pod = _pod_spec(render("spi-triage"), "spi-triage")
        assert "s3-writer" not in [_g(v)["name"] for v in _l(pod["volumes"])]
        env = {_g(e)["name"]: _g(e).get("value") for e in _l(_g(_l(pod["containers"])[0])["env"])}
        assert env["SPI_EVIDENCE_BACKEND"] == "legacy"
        assert env["WRITE_ENABLED"] == "true"

    def test_activation_and_rollback_mount_and_network(self) -> None:
        """Mount the writer secret only for the enabled backend and keep rollback legacy."""
        for toggle, backend in [("enabled", "s3"), ("retainCredentials", "legacy")]:
            docs = render(
                "spi-triage",
                "s3Evidence." + toggle + "=true",
                "s3Evidence.writerSecret=spi-evidence-writer",
            )
            pod = _pod_spec(docs, "spi-triage")
            volume = next(v for v in _l(pod["volumes"]) if _g(v)["name"] == "s3-writer")
            assert _g(_g(volume)["secret"])["secretName"] == "spi-evidence-writer"
            assert _g(_g(volume)["secret"])["defaultMode"] == WRITER_SECRET_DEFAULT_MODE
            env = {
                _g(e)["name"]: _g(e).get("value") for e in _l(_g(_l(pod["containers"])[0])["env"])
            }
            assert env["SPI_EVIDENCE_BACKEND"] == backend
            assert env["SPI_S3_WRITER_FILE"] == "/s3-writer/credentials.json"
            policy = _g(resource(docs, "NetworkPolicy", "spi-triage")["spec"])
            rule = next(
                r
                for r in _l(policy["egress"])
                if _g(r)["ports"] == [{"port": 9000, "protocol": "TCP"}]
            )
            assert _g(rule)["to"] == [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "rustfs"}},
                    "podSelector": {"matchLabels": {"app": "rustfs"}},
                }
            ]

    def test_fail_closed_secret(self) -> None:
        """Reject writer secret names that are empty or belong to another principal."""
        for name in ["", "rustfs-root", "rustfs-reader", "spi-triage"]:
            result = subprocess.run(
                [
                    "helm",
                    "template",
                    "test",
                    str(ROOT / "charts/spi-triage"),
                    "--set",
                    "s3Evidence.enabled=true",
                    "--set",
                    "s3Evidence.writerSecret=" + name,
                ],
                capture_output=True,
                check=False,
            )
            assert result.returncode != 0

    def test_root_exact_spi_peer(self) -> None:
        """Admit only the SPI triage peer, and no peers when the writer is off."""
        docs = render("rustfs", "enabled=true", "spiWriter.enabled=true")
        policy = _g(resource(docs, "NetworkPolicy", "rustfs-isolation")["spec"])
        assert policy["ingress"] == [
            {
                "from": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "automation"}
                        },
                        "podSelector": {"matchLabels": {"app": "spi-triage"}},
                    }
                ],
                "ports": [{"port": 9000, "protocol": "TCP"}],
            }
        ]
        assert (
            _g(
                resource(render("rustfs", "enabled=true"), "NetworkPolicy", "rustfs-isolation")[
                    "spec"
                ]
            )["ingress"]
            == []
        )

    def test_cats_media_is_a_separate_peer(self) -> None:
        """Keep the cats peer distinct from SPI, and absent when both writers are off."""
        docs = render("rustfs", "enabled=true", "catsMedia.enabled=true", "spiWriter.enabled=true")
        policy = _g(resource(docs, "NetworkPolicy", "rustfs-isolation")["spec"])
        peers = [_g(rule)["from"] for rule in _l(policy["ingress"])]
        assert [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "cats"}},
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "cats"}},
            }
        ] in peers
        assert [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "automation"}},
                "podSelector": {"matchLabels": {"app": "spi-triage"}},
            }
        ] in peers
        assert (
            _g(
                resource(render("rustfs", "enabled=true"), "NetworkPolicy", "rustfs-isolation")[
                    "spec"
                ]
            )["ingress"]
            == []
        )


if __name__ == "__main__":
    unittest.main()
