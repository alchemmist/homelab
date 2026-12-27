"""Pin the preview credential and storage network boundaries."""

import runpy
from unittest.mock import MagicMock, patch

import yaml

from ci.quality.common import command


def test_preview_scope() -> None:
    """Only the API writes; the worker gets the transport key and nothing else."""
    args = ["helm", "template", "monori", "charts/monori", "-n", "monori"]
    assert "monori-bank-preview" not in command(args, timeout=60).stdout
    live = command([*args, "-f", "deploy/monori/values.yaml"], timeout=60).stdout
    assert "MONORI_LOCAL_PREVIEW" not in live
    expected = {
        ("Deployment", "monori-sync", "sync"): {"MONORI_BANK_PREVIEW_KEY": "transport"},
        ("Deployment", "monori-back", "back"): {
            "MONORI_BANK_PREVIEW_KEY": "transport",
            "MONORI_PREVIEW_STORAGE_KEY": "storage",
            "MONORI_PREVIEW_S3_ACCESS": "access",
            "MONORI_PREVIEW_S3_SECRET": "secret",
        },
    }
    for obj in yaml.safe_load_all(live):
        if not obj or obj["kind"] not in {"Deployment", "Job"}:
            continue
        spec = obj["spec"]["template"]["spec"]
        assert "monori-bank-preview" not in str(spec.get("volumes", []))
        for container in [*spec.get("initContainers", []), *spec.get("containers", [])]:
            assert "monori-bank-preview" not in str(container.get("envFrom", []))
            refs = []
            for entry in container.get("env", []):
                ref = entry.get("valueFrom", {}).get("secretKeyRef", {})
                if ref.get("name") == "monori-bank-preview":
                    assert not ref.get("optional", False)
                    refs.append((entry["name"], ref["key"]))
            identity = (obj["kind"], obj["metadata"]["name"], container["name"])
            assert sorted(refs) == sorted(expected.pop(identity, {}).items()), identity
    assert not expected


def test_preview_ingress() -> None:
    """No new access to console or from other Monori pods."""
    args = ["helm", "template", "rustfs", "charts/rustfs", "-n", "rustfs"]
    assert (
        "rustfs-monori-previews"
        not in command([*args, "--set", "enabled=true"], timeout=60).stdout
    )
    live = command(
        [*args, "-f", "charts/rustfs/values-foundation-live.yaml"], timeout=60
    ).stdout
    policy = next(
        obj
        for obj in yaml.safe_load_all(live)
        if obj and obj["metadata"]["name"] == "rustfs-monori-previews"
    )
    assert policy["spec"] == {
        "podSelector": {"matchLabels": {"app": "rustfs"}},
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "monori"}
                        },
                        "podSelector": {"matchLabels": {"app": "monori-back"}},
                    }
                ],
                "ports": [{"port": 9000, "protocol": "TCP"}],
            }
        ],
    }


def test_preview_reader() -> None:
    """Only the original pulls request receives the optional bearer credential."""
    pulls = runpy.run_path("deploy/monori-beta/config/reconcile.py")["github_pulls"]
    transport = MagicMock()
    transport.return_value.__enter__.return_value.read.return_value = b"{}"
    with (
        patch.dict(pulls.__globals__, urlopen=transport),
        patch("pathlib.Path.read_text", side_effect=[FileNotFoundError, "example\n"]),
    ):
        pulls("/1")
        pulls("/1")
    anonymous, authenticated = (call.args[0] for call in transport.call_args_list)
    assert not anonymous.has_header("Authorization")
    assert authenticated.get_header("Authorization") == "Bearer example"
    assert "Authorization" not in authenticated.headers
