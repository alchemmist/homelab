from copy import deepcopy
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES


def test_intact_rollback_and_uncertain_cas(tmp_path):
    root = tmp_path / "owner"
    initialize(root)
    pins = {
        s: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for s in SITES
    }
    obj = {
        "kind": "ConfigMap",
        "metadata": {
            "name": "floor",
            "namespace": "default",
            "uid": "original",
            "resourceVersion": "1",
        },
        "data": {"generation": "0"},
    }
    lost = False

    def patch(ops):
        assert [o["value"] for o in ops[:3]] == [
            "original",
            obj["metadata"]["resourceVersion"],
            obj["data"]["generation"],
        ]
        obj["data"]["generation"] = ops[3]["value"]
        obj["metadata"]["resourceVersion"] = str(
            int(obj["metadata"]["resourceVersion"]) + 1
        )
        if lost:
            raise TimeoutError
        return deepcopy(obj)

    a = ConfigMapAnchor("floor", "default", "original", lambda: deepcopy(obj), patch)
    owner = FencedOwner(root, pins, anchor=a)
    owner.begin(83)
    old = (root / "floor").read_bytes()
    owner.begin(84)
    new = (root / "floor").read_bytes()
    owner.close()
    (root / "floor").write_bytes(old)
    with pytest.raises(ValueError, match="MISMATCH"):
        FencedOwner(root, pins, anchor=a)
    assert (root / "floor").read_bytes() == old and obj["data"]["generation"] == "84"
    (root / "floor").write_bytes(new)
    x = FencedOwner(root, pins, anchor=a)
    lost = True
    with pytest.raises(TimeoutError):
        x.begin(85)
    with pytest.raises(ValueError, match="CLOSED"):
        x.current()
    with pytest.raises(ValueError, match="MISMATCH"):
        FencedOwner(root, pins, anchor=a)
    obj["metadata"]["uid"] = "replacement"
    with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
        FencedOwner(root, pins, anchor=a)
