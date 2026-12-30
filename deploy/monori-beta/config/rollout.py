"""Publish only cached, public preview readiness; HTTP requests never query Kubernetes."""

from __future__ import annotations

import hashlib
import json
import re
import ssl
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import TypedDict, cast
from urllib.request import Request, urlopen

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
TLS = ssl.create_default_context(cafile=str(SA / "ca.crt"))
MAX_AGE = 35
OWNER = "platform.kosm.io/service-uid"
REGISTRY = "harbor.socrat.alchemmist.xyz/monori-beta/"


class Cache:
    """Publish the timestamp and records together as one snapshot."""

    snapshot: tuple[float, dict[str, dict[str, object]]] = (0.0, {})


class Preview(TypedDict):
    """Fields consumed from each KosmService."""

    metadata: Metadata
    spec: dict[str, str]
    status: Status


class Metadata(TypedDict):
    """Preview identity and revision."""

    name: str
    uid: str
    generation: int
    annotations: dict[str, str]


class Status(TypedDict, total=False):
    """Observed readiness fields."""

    phase: str
    postgresReady: bool
    observedGeneration: int
    current: dict[str, str]


class Container(TypedDict):
    """Kubelet observations, not the requested pod spec."""

    name: str
    ready: bool
    imageID: str
    containerID: str


class PodStatus(TypedDict, total=False):
    """Runtime and probe results can be absent while starting."""

    containerStatuses: list[Container]
    conditions: list[dict[str, str]]


class PodMetadata(TypedDict):
    """Bind pods to the specific service incarnation."""

    labels: dict[str, str]
    uid: str


class Pod(TypedDict):
    """Only the fields needed to identify serving replicas."""

    metadata: PodMetadata
    status: PodStatus


def replica(pod: Pod, image: str) -> tuple[str, str] | None:
    """Reject terminating, unready, ambiguous and mismatched containers."""
    status = pod.get("status", PodStatus())
    containers = status.get("containerStatuses", [])
    ready = any(
        c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions", [])
    )
    if not ready or "deletionTimestamp" in pod["metadata"] or len(containers) != 1:
        return None
    app = containers[0]
    if (
        app.get("name") != "app"
        or app.get("ready") is not True
        or app.get("imageID", "").removeprefix("docker-pullable://") != image
        or not app.get("containerID")
    ):
        return None
    return pod["metadata"]["uid"], app["containerID"]


def workload(meta: Metadata, image: str, pods: list[Pod], sample: int) -> dict[str, object] | None:
    """Expose only a confirmed digest and an opaque replica-set identity."""
    repository, _, digest = image.partition("@")
    if repository != REGISTRY + meta["name"] or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return None
    identities = []
    for pod in pods:
        if pod["metadata"]["labels"].get(OWNER) != meta["uid"]:
            continue
        identity = replica(pod, image)
        if identity is None:
            return None
        identities.append(identity)
    if not identities:
        return None
    identity_data = json.dumps([meta["uid"], meta["generation"], sorted(identities)])
    return {
        "digest": digest,
        "generation": hashlib.sha256(identity_data.encode()).hexdigest(),
        "sample": sample,
    }


def read(path: str) -> dict[str, object]:
    """Fetch one Kubernetes API object."""
    req = Request(
        "https://kubernetes.default.svc/" + path,
        headers={"Authorization": "Bearer " + (SA / "token").read_text()},
    )
    with urlopen(req, context=TLS, timeout=5) as response:
        result: dict[str, object] = json.load(response)
        return result


def read_pods() -> list[Pod]:
    """Keep the existing readiness API working during RBAC rollout or pod API errors."""
    try:
        response = read("api/v1/namespaces/monori-beta/pods?labelSelector=" + OWNER)
        return cast("list[Pod]", response["items"])
    except (OSError, ValueError, KeyError) as error:
        print("Pod observation unavailable:", type(error).__name__, flush=True)
        return []


def refresh() -> None:
    """Periodically replace the last successful snapshot."""
    while True:
        try:
            app = read("apis/argoproj.io/v1alpha1/namespaces/argocd/applications/monori-beta")[
                "status"
            ]
            resources = read("apis/platform.kosm.io/v1alpha1/namespaces/monori-beta/kosmservices")
            app_status = cast("dict[str, dict[str, str]]", app)
            pods = read_pods()
            sample = time.time_ns() // 1_000_000
            values: dict[str, dict[str, object]] = {}
            for item in cast("list[Preview]", resources["items"]):
                meta, status = item["metadata"], item.get("status", Status())
                values[meta["name"]] = {
                    "sha": meta.get("annotations", {}).get("monori.alchemmist.xyz/head-sha"),
                    "argoSync": app_status["sync"]["status"],
                    "argoHealth": app_status["health"]["status"],
                    "ready": status.get("phase") == "Ready"
                    and status.get("postgresReady") is True
                    and status.get("observedGeneration") == meta["generation"]
                    and status.get("current", {}).get("image") == item["spec"]["image"],
                }
                record = values[meta["name"]]
                if (
                    record["ready"]
                    and record["argoSync"] == "Synced"
                    and record["argoHealth"] == "Healthy"
                ):
                    record["workload"] = workload(meta, item["spec"]["image"], pods, sample)
            Cache.snapshot = time.monotonic(), values
        except (OSError, ValueError, KeyError) as error:
            print("Refresh failed:", type(error).__name__, flush=True)
        time.sleep(12)


class Handler(BaseHTTPRequestHandler):
    """Serve preview readiness from memory."""

    def do_GET(self) -> None:
        """Return a fresh record for one preview."""
        match = re.fullmatch(r"/status/(monori-pr-[1-9][0-9]{0,9})", self.path)
        updated, records = Cache.snapshot
        if not match or match[1] not in records:
            self.send_error(404)
        elif time.monotonic() - updated > MAX_AGE:
            self.send_error(503)
        else:
            body = json.dumps(records[match[1]]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


if __name__ == "__main__":
    Thread(target=refresh, daemon=True).start()
    HTTPServer(("", 8080), Handler).serve_forever()
