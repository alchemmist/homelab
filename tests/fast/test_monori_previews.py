"""Pin the preview credential and storage network boundaries."""

import yaml

from ci.quality.common import command


def test_preview_scope() -> None:
    """Only the API writes; the worker gets the transport key and nothing else."""
    args = ["helm", "template", "monori", "charts/monori", "-n", "monori"]
    assert "monori-bank-preview" not in command(args, timeout=60).stdout
    live = command([*args, "-f", "deploy/monori/values.yaml"], timeout=60).stdout
    assert live.count("name: monori-bank-preview") == 5
    assert "MONORI_LOCAL_PREVIEW" not in live
    for obj in yaml.safe_load_all(live):
        if obj and obj["kind"] == "Deployment":
            spec = obj["spec"]["template"]["spec"]
            for container in [*spec.get("initContainers", []), *spec["containers"]]:
                refs = [
                    entry.get("valueFrom", {}).get("secretKeyRef", {})
                    for entry in container.get("env", [])
                ]
                keys = [ref["key"] for ref in refs if ref.get("name") == "monori-bank-preview"]
                assert keys == {
                    "sync": ["transport"],
                    "back": ["transport", "storage", "access", "secret"],
                }.get(container["name"], [])


def test_preview_ingress() -> None:
    """No new access to console or from other Monori pods."""
    args = ["helm", "template", "rustfs", "charts/rustfs", "-n", "rustfs"]
    assert (
        "rustfs-monori-previews" not in command([*args, "--set", "enabled=true"], timeout=60).stdout
    )
    live = command([*args, "-f", "charts/rustfs/values-foundation-live.yaml"], timeout=60).stdout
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
