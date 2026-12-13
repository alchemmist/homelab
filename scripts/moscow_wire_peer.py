"""Read-only preflight for the DNS-isolated Moscow wire Job and its overlays."""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import TypedDict, cast

NS = "traefik-moscow"
NODE = "socrat-4"
LABEL = "app.kubernetes.io/name"
SOURCE = Path(__file__).resolve().parents[1] / "deploy/public-web/moscow-wire-check/check.py"
WEB = {("web", 80, 8080), ("websecure", 443, 8443)}


def require(*, ok: bool) -> None:
    """Reject any ambiguous mapping before reporting the peer as verified."""
    if not ok:
        msg = "Unverified Moscow wire peer"
        raise ValueError(msg)


class Metadata(TypedDict, total=False):
    """Identity fields consumed by the peer verification."""

    uid: str
    deletionTimestamp: str
    labels: dict[str, str]
    ownerReferences: list[dict[str, object]]


class ServiceSpec(TypedDict):
    """Selector, addresses and ports of the owned peer service."""

    type: str
    clusterIP: str
    clusterIPs: list[str]
    selector: dict[str, str]
    ports: list[dict[str, str | int]]


class Endpoint(TypedDict):
    """Peer pod location and readiness."""

    nodeName: str
    conditions: dict[str, bool]
    addresses: list[str]
    targetRef: dict[str, str]


class Slice(TypedDict):
    """Fields tying an endpoint to the selected service."""

    metadata: Metadata
    addressType: str
    ports: list[dict[str, str | int]]
    endpoints: list[Endpoint]


class PodStatus(TypedDict):
    """Pod status observed independently of the slice."""

    phase: str
    podIP: str
    conditions: list[dict[str, str]]


def get(path: str) -> dict[str, object]:
    """Read one API resource without following discovery results or running a Job."""
    result = subprocess.check_output(
        ["kubectl", "--context", "Socrat", "--request-timeout=6s", "get", "--raw=" + path],
        stderr=subprocess.PIPE,
        timeout=9,
    )
    return cast("dict[str,object]", json.loads(result))


def verify() -> None:
    """Bind the checked-in fixed peer to Service, controller slice and Ready Pod."""
    (peer,) = re.findall(r'^PEER = "([0-9.]+)"$', SOURCE.read_text(), re.MULTILINE)
    base = f"/api/v1/namespaces/{NS}"
    svc = get(f"{base}/services/{NS}")
    meta = cast("Metadata", svc["metadata"])
    spec = cast("ServiceSpec", svc["spec"])
    require(
        ok=bool(meta["uid"])
        and not meta.get("deletionTimestamp")
        and spec["type"] == "ClusterIP"
        and spec["clusterIP"] == peer
        and spec["clusterIPs"] == [peer]
        and spec["selector"] == {LABEL: NS}
    )
    require(
        ok={
            (p["name"], p["port"], p["targetPort"])
            for p in spec["ports"]
            if p["protocol"] == "TCP" and p["port"] in (80, 443)
        }
        == WEB
    )
    listing = get(
        f"/apis/discovery.k8s.io/v1/namespaces/{NS}/endpointslices?labelSelector=kubernetes.io%2Fservice-name%3D{NS}"
    )
    require(ok=not cast("dict[str,str]", listing.get("metadata", {})).get("continue"))
    (item,) = cast("list[Slice]", listing["items"])
    sm = item["metadata"]
    (owner,) = sm["ownerReferences"]
    require(
        ok=not sm.get("deletionTimestamp")
        and sm["labels"]["kubernetes.io/service-name"] == NS
        and sm["labels"]["endpointslice.kubernetes.io/managed-by"]
        == "endpointslice-controller.k8s.io"
        and item["addressType"] == "IPv4"
        and owner["controller"] is True
        and owner["apiVersion"] == "v1"
        and owner["kind"] == "Service"
        and owner["name"] == NS
        and owner["uid"] == meta["uid"]
    )
    require(
        ok={
            (p["name"], p["port"])
            for p in item["ports"]
            if p["protocol"] == "TCP" and p["name"] in ("web", "websecure")
        }
        == {(name, target) for name, _, target in WEB}
    )
    (ep,) = item["endpoints"]
    ref = ep["targetRef"]
    require(
        ok=ep["nodeName"] == NODE
        and ep["conditions"] == {"ready": True, "serving": True, "terminating": False}
        and ref["kind"] == "Pod"
        and ref["namespace"] == NS
        and bool(re.fullmatch(r"traefik-moscow-[a-z0-9-]+", ref["name"]))
    )
    pod = get(f"{base}/pods/{ref['name']}")
    pm = cast("Metadata", pod["metadata"])
    status = cast("PodStatus", pod["status"])
    require(
        ok=not pm.get("deletionTimestamp")
        and pm["uid"] == ref["uid"]
        and bool(pm["uid"])
        and pm["labels"][LABEL] == NS
        and cast("dict[str,object]", pod["spec"])["nodeName"] == NODE
        and status["phase"] == "Running"
        and [status["podIP"]] == ep["addresses"]
        and [c["status"] for c in status["conditions"] if c["type"] == "Ready"] == ["True"]
    )


if __name__ == "__main__":
    try:
        verify()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        sys.exit("moscow-wire-peer-unverified")
    sys.stdout.write("moscow-wire-peer-matched node=socrat-4 tcp=80,443\n")
