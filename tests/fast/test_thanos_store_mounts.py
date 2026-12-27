"""Store gateways read shelf blocks and write their separate local index cache."""

import pytest
import yaml

from ci.quality.common import command


@pytest.mark.parametrize("phase", ["local", "local-hold", "cold", "shared-hold", "shared"])
def test_only_store_gateways_mount_the_shelf_read_only(phase: str) -> None:
    rendered = command(
        [
            "helm",
            "template",
            "thanos",
            "charts/thanos",
            "--set",
            f"fivePhase={phase}",
            "--set=warmColdMove=source",
        ],
        timeout=60,
    )
    seen = set()
    for doc in yaml.safe_load_all(rendered.stdout):
        if not doc or doc["kind"] != "Deployment":
            continue
        name = doc["metadata"]["name"]
        if name not in {
            f"thanos-{role}-{tier}" for role in ("store", "compactor") for tier in ("5m", "1h")
        }:
            continue
        container = doc["spec"]["template"]["spec"]["containers"][0]
        mounts = {mount["name"]: mount for mount in container["volumeMounts"]}
        store = name.startswith("thanos-store-")
        assert mounts["shelf"].get("readOnly", False) is store
        if store:
            assert f"--data-dir={mounts['data']['mountPath']}" in container["args"]
            assert not mounts["data"].get("readOnly", False)
        seen.add(name)
    assert seen == {
        f"thanos-{role}-{tier}" for role in ("store", "compactor") for tier in ("5m", "1h")
    }
