"""Exercise the isolated Job's preflight without a live API or HTTP probe."""

import re
from unittest.mock import patch

import pytest

from scripts import moscow_wire_peer as wire


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "vip",
        "selector",
        "mapping",
        "owner",
        "ports",
        "multiple",
        "draining",
        "wrong-node",
        "other-pod",
        "address",
        "not-ready",
        "partial",
    ],
)
def test_mapping(case: str) -> None:
    """Reject stale reservations, wrong workloads, partial results and endpoint churn."""
    ns = wire.NS
    (peer,) = re.findall(r'^PEER = "([0-9.]+)"$', wire.SOURCE.read_text(), re.MULTILINE)
    vip = "10.43.1.1" if case == "vip" else peer
    svc = {
        "metadata": {"uid": "service"},
        "spec": {
            "type": "ClusterIP",
            "clusterIP": vip,
            "clusterIPs": [vip],
            "selector": {wire.LABEL: "other" if case == "selector" else ns},
            "ports": [
                {"protocol": "TCP", "name": n, "port": p, "targetPort": t + int(case == "mapping")}
                for n, p, t in wire.WEB
            ],
        },
    }
    owner = {
        "apiVersion": "v1",
        "kind": "Service",
        "name": ns,
        "controller": True,
        "uid": "old" if case == "owner" else "service",
    }
    ep = {
        "nodeName": wire.NODE,
        "conditions": {"ready": True, "serving": True, "terminating": case == "draining"},
        "addresses": ["10.42.1.9"],
        "targetRef": {"kind": "Pod", "namespace": ns, "name": ns + "-abc", "uid": "pod"},
    }
    item = {
        "metadata": {
            "labels": {
                "kubernetes.io/service-name": ns,
                "endpointslice.kubernetes.io/managed-by": "endpointslice-controller.k8s.io",
            },
            "ownerReferences": [owner],
        },
        "addressType": "IPv4",
        "ports": [
            {"protocol": "TCP", "name": n, "port": t + int(case == "ports")} for n, _, t in wire.WEB
        ],
        "endpoints": [ep],
    }
    listing = {
        "metadata": {"continue": "cursor" if case == "partial" else ""},
        "items": [item, item] if case == "multiple" else [item],
    }
    pod = {
        "metadata": {"uid": "old" if case == "other-pod" else "pod", "labels": {wire.LABEL: ns}},
        "spec": {"nodeName": "other" if case == "wrong-node" else wire.NODE},
        "status": {
            "phase": "Running",
            "podIP": "10.42.1.8" if case == "address" else "10.42.1.9",
            "conditions": [{"type": "Ready", "status": "False" if case == "not-ready" else "True"}],
        },
    }
    with patch.object(wire, "get", side_effect=[svc, listing, pod]) as read:
        if case == "ok":
            wire.verify()
            assert read.call_args.args == (f"/api/v1/namespaces/{ns}/pods/{ns}-abc",)
        else:
            with pytest.raises(ValueError):
                wire.verify()
