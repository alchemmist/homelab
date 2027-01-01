#!/usr/bin/env python3
"""Compare pinned application versions with the newest stable GitHub release."""

import http.client
import json
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TypedDict, cast, override

type Version = tuple[int, int, int]
type Target = Mapping[str, str]
type Images = Mapping[str, str | None]


class Release(TypedDict, total=False):
    """Fields used to rank GitHub releases and versioned image tags."""

    draft: bool
    prerelease: bool
    tag_name: str


class Sample(TypedDict):
    """Labels and gauges for one update-watch target."""

    app: str
    title: str
    current: str
    latest: str
    available: int
    success: int


VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
UNSTABLE_RE = re.compile(r"(rc|alpha|beta|preview|dev|snapshot)", re.IGNORECASE)


def parse_version(text: str | None) -> Version | None:
    """Return the first dotted version triple embedded in the text."""
    match = VERSION_RE.search(text or "")
    if not match:
        return None
    return int(match[1]), int(match[2]), int(match[3])


def format_version(version: Version) -> str:
    """Render one version triple as dotted text."""
    return ".".join(str(part) for part in version)


def latest_stable(releases: Iterable[Release]) -> tuple[Version | None, str | None]:
    """Return the newest stable release version and its tag."""
    best = None
    best_tag = None
    for release in releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        tag = release.get("tag_name") or ""
        if UNSTABLE_RE.search(tag):
            continue
        version = parse_version(tag)
        if version is None:
            continue
        if best is None or version > best:
            best = version
            best_tag = tag
    return best, best_tag


def escape_label(value: object) -> str:
    """Make one metric label value Prometheus-safe."""
    return str(value).replace("\\", r"\\").replace("\n", r"\n").replace('"', r"\"")


def fetch_releases(repo: str, timeout: int) -> list[Release]:
    """Fetch the newest GitHub releases page for one repository."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases?per_page=30",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "socrat-update-watch",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if not isinstance(payload, list):
        message = f"unexpected GitHub response for {repo}"
        raise TypeError(message)
    return payload


def searxng_image_tags(timeout: int) -> list[Release]:
    """Fetch rolling Docker Hub tags; upstream publishes no GitHub Releases."""
    tag_url = (
        "https://hub.docker.com/v2/repositories/searxng/searxng"
        "/tags?page_size=100&ordering=last_updated"
    )
    with urllib.request.urlopen(tag_url, timeout=timeout) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        msg = "unexpected Docker Hub response"
        raise TypeError(msg)
    return [
        {"tag_name": item["name"]}
        for item in payload["results"]
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}-[0-9a-f]{7,40}", item["name"])
    ]


def version_from_image(image: str | None) -> Version | None:
    """Extract the version embedded in an image tag, ignoring digest-only refs."""
    if not image:
        return None
    ref = image.split("@", 1)[0]
    slash = ref.rfind("/")
    colon = ref.rfind(":")
    if colon <= slash:
        return None
    return parse_version(ref[colon + 1 :])


def installed_version(target: Target, images: Images | None) -> Version | None:
    """Return the deployed image version, or the catalog pin when unknown."""
    image = None if images is None else images.get(target["id"])
    live = version_from_image(image)
    if live is not None:
        return live
    return parse_version(str(target.get("current", "")))


def probe_target(
    target: Target,
    current: Version | None,
    fetch: Callable[[str, int], Iterable[Release]],
    timeout: int,
) -> Version:
    """Resolve one target's newest stable release or fail with a reason."""
    if current is None:
        message = "current version is not a dotted triple"
        raise ValueError(message)
    releases = (
        searxng_image_tags(timeout)
        if target.get("source") == "searxng-image-tags"
        else fetch(target["github"], timeout)
    )
    latest, _tag = latest_stable(releases)
    if latest is None:
        message = "no stable release"
        raise ValueError(message)
    return latest


def evaluate(
    targets: Iterable[Target],
    fetch: Callable[[str, int], Iterable[Release]],
    timeout: int,
    images: Images | None = None,
) -> list[Sample]:
    """Evaluate every catalog target into one metrics sample list."""
    samples: list[Sample] = []
    for target in targets:
        app = target["id"]
        current = installed_version(target, images)
        sample: Sample = {
            "app": app,
            "title": target.get("title") or app,
            "current": format_version(current) if current else "",
            "latest": "",
            "available": 0,
            "success": 0,
        }
        try:
            latest = probe_target(target, current, fetch, timeout)
        except (
            http.client.HTTPException,
            OSError,
            urllib.error.URLError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
        ):
            sample["success"] = 0
        else:
            sample["latest"] = format_version(latest)
            if current is not None:
                sample["available"] = 1 if latest > current else 0
            sample["success"] = 1
        samples.append(sample)
    return samples


def render_metrics(samples: Iterable[Sample]) -> str:
    """Render one Prometheus exposition of update-watch samples."""
    lines = [
        (
            "# HELP socrat_software_update_available Pinned version is older"
            " than the newest stable GitHub release."
        ),
        "# TYPE socrat_software_update_available gauge",
        "# HELP socrat_software_update_check_success Latest-release lookup succeeded.",
        "# TYPE socrat_software_update_check_success gauge",
    ]
    for sample in samples:
        labels = (
            f'app="{escape_label(sample["app"])}",'
            f'title="{escape_label(sample["title"])}",'
            f'current="{escape_label(sample["current"])}",'
            f'latest="{escape_label(sample["latest"])}"'
        )
        lines.append(f"socrat_software_update_available{{{labels}}} {sample['available']}")
        lines.append(
            "socrat_software_update_check_success"
            f'{{app="{escape_label(sample["app"])}"}} {sample["success"]}'
        )
    return "\n".join(lines) + "\n"


class State:
    """Mutable state collected by the update watcher."""

    def __init__(self) -> None:
        """Create shared metrics state guarded by one lock."""
        self.lock = threading.Lock()
        self.body = render_metrics([]).encode()

    def update(self, samples: Iterable[Sample]) -> None:
        """Regenerate the metrics body from fresh samples under the lock."""
        body = render_metrics(samples).encode()
        with self.lock:
            self.body = body


DIAGNOSTIC_WARNINGS = frozenset(
    {
        "KubePodNotReady",
        "KubeJobFailed",
        "KubeDeploymentReplicasMismatch",
        "KubeDeploymentRolloutStuck",
        "KubeDaemonSetRolloutStuck",
        "KubeDaemonSetMisScheduled",
        "SocratSoftwareUpdateAvailable",
    }
)


def warning_node(name: str, labels: Mapping[str, object]) -> str | None:
    """Identify the shared node target of node and peer warnings."""
    if name in {
        "KubeNodeNotReady",
        "KubeNodeUnreachable",
        "KubeletInstanceUnreachable",
        "SocratNodeMetricsStale",
    } and labels.get("node"):
        return str(labels["node"])
    if name == "SocratWireGuardPeerUnreachable" and labels.get("target"):
        return str(labels["target"])
    return None


def warning_key(labels: Mapping[str, object], index: int) -> tuple[str, ...] | None:
    """Group review work, not causes. Keep unknown and incomplete warnings independent."""
    name = str(labels["alertname"])
    scope = (str(labels.get("cluster", "")), str(labels.get("prometheus", "")))
    if name in DIAGNOSTIC_WARNINGS:
        return None
    if name == "RabbitMQDeliveryStale" and labels.get("rabbitmq_tier") and labels.get("namespace"):
        return (
            "Delivery",
            *scope,
            str(labels["namespace"]),
            str(labels["rabbitmq_tier"]),
        )
    return observation_key(name, labels, scope, index)


def observation_key(
    name: str, labels: Mapping[str, object], scope: tuple[str, str], index: int
) -> tuple[str, ...]:
    """Group related observations within a monitoring scope."""
    if node := warning_node(name, labels):
        return ("Node", *scope, node)
    if (
        name.startswith("SocratService")
        and name.endswith("Unavailable")
        and labels.get("service_id")
    ):
        return ("Service", *scope, name, str(labels["service_id"]))
    if name in {
        "KubePodCrashLooping",
        "SocratContainerRestartsFrequent",
    } and labels.get("uid"):
        return ("Restarts", *scope, str(labels["uid"]))
    if labels.get("namespace") == "cattle-monitoring-system" and (
        name in {"ThanosCascadeStale", "ThanosCompactorScaledDown"}
        or (name == "SocratScheduledJobStale" and labels.get("cronjob") == "thanos-cascade")
        or (name == "TargetDown" and labels.get("job") == "cattle-monitoring-system/thanos")
    ):
        return ("Thanos", *scope)
    return ("Other", str(index))


MESH_NODES = frozenset(f"socrat-{n}" for n in range(6))
LOCAL_PROMETHEUS = "cattle-monitoring-system/kube-prometheus-stack-prometheus"
REVIEW_QUERY = " or ".join(
    f'label_replace(({expression}), "observation", "{kind}", "", "")'
    for kind, expression in (
        (
            "ready",
            (
                'max by(node)(kube_node_status_condition{job="kube-state-metrics",'
                'condition="Ready",status="true"} and (time() - '
                'timestamp(kube_node_status_condition{job="kube-state-metrics",'
                'condition="Ready",status="true"}) < 90))'
            ),
        ),
        (
            "kubelet",
            (
                '(min by(node)(up{job="kubelet"}) == max '
                'by(node)(up{job="kubelet"})) and (count by(node)(time() - '
                'timestamp(up{job="kubelet"}) < 90) == 3)'
            ),
        ),
        (
            "mesh",
            (
                "max by(source,target)(socrat_wg_mesh_reachable and "
                "ignoring(target) (socrat_wg_mesh_checked_seconds > time() - 180))"
            ),
        ),
    )
)


def load_review_evidence() -> dict[str, str]:
    """Return only verified aggregate-to-node mappings; incomplete data never lowers counts."""
    url = "http://kube-prometheus-stack-prometheus:9090/api/v1/query?" + urllib.parse.urlencode(
        {"query": REVIEW_QUERY}
    )
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            data = json.load(response)
        if data.get("status") != "success" or data.get("warnings"):
            return {}
        return review_evidence(data["data"]["result"])
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return {}


class ReviewRow(TypedDict):
    """Prometheus instant vector sample."""

    metric: dict[str, str]
    value: list[str]


def review_evidence(rows: list[ReviewRow]) -> dict[str, str]:
    """Require one unavailable node and complete positive observations elsewhere."""
    ready: dict[str, str] = {}
    kubelets: dict[str, str] = {}
    mesh: dict[tuple[str, str], str] = {}
    for row in rows:
        labels = row["metric"]
        kind = labels["observation"]
        value = row["value"][1]
        if value not in ("0", "1"):
            return {}
        if kind == "mesh":
            mesh[labels["source"], labels["target"]] = value
        elif kind in ("ready", "kubelet"):
            (ready if kind == "ready" else kubelets)[labels["node"]] = value
    failed = [name for name, value in ready.items() if value == "0"]
    if len(failed) != 1 or ready.keys() != MESH_NODES:
        return {}
    node = failed[0]
    result = {}
    if kubelets == ready:
        result["TargetDown"] = node
    expected = {
        (source, target): ("0" if target == node else "1")
        for source in MESH_NODES - {node}
        for target in MESH_NODES - {source}
    }
    if mesh == expected:
        result["SocratWireGuardMeshProbesIncomplete"] = node
    return result


def actionable_metrics(alerts: object, evidence: Mapping[str, str] | None = None) -> bytes:
    """Count Alertmanager instances after silencing and inhibition, not rule states."""
    if not isinstance(alerts, list):
        msg = "expected Alertmanager alert list"
        raise TypeError(msg)
    counts = {"critical": 0, "warning": 0}
    groups: set[tuple[str, ...]] = set()
    diagnostics = 0
    roots = set()
    candidates = {}
    for index, alert in enumerate(alerts):
        entry = cast("dict[str, object]", alert)
        labels = cast("dict[str, object]", entry["labels"])
        severity = labels.get("severity")
        status = cast("dict[str, object]", entry["status"])
        if (
            status["state"] == "active"
            and isinstance(severity, str)
            and severity in counts
            and str(labels["alertname"]) not in {"Watchdog", "InfoInhibitor"}
        ):
            counts[severity] += 1
            if severity == "warning":
                key = warning_key(labels, index)
                name = str(labels["alertname"])
                if (
                    evidence
                    and labels.get("prometheus") == LOCAL_PROMETHEUS
                    and not labels.get("cluster")
                ):
                    if name == "KubeNodeNotReady" and key:
                        roots.add(key)
                    elif (
                        name in evidence
                        and key
                        and (
                            name == "SocratWireGuardMeshProbesIncomplete"
                            or (
                                name == "TargetDown"
                                and labels.get("job") == "kubelet"
                                and labels.get("namespace") == "kube-system"
                                and labels.get("service") == "kube-prometheus-stack-kubelet"
                            )
                        )
                    ):
                        candidates[key] = ("Node", "", LOCAL_PROMETHEUS, evidence[name])
                if key is None:
                    diagnostics += 1
                else:
                    groups.add(key)
    linked = {key for key, root in candidates.items() if roots == {root}}
    groups.difference_update(linked)
    output = f"socrat_warning_linked_aggregates {len(linked)}\n"
    output += "".join(
        f'socrat_actionable_alerts{{severity="{severity}"}} {count}\n'
        for severity, count in counts.items()
    )
    output += f"socrat_warning_review_groups {len(groups)}\n"
    output += f"socrat_warning_diagnostic_instances {diagnostics}\n"
    for area in ("Node", "Service", "Delivery", "Restarts", "Thanos", "Other"):
        count = sum(key[0] == area for key in groups)
        output += f'socrat_warning_review_by_area{{area="{area}"}} {count}\n'
    return output.encode()


def serve(state: State, port: int) -> None:
    """Serve metrics and actionable-alert endpoints until the process stops.

    Reviewed: the pod's service port intentionally publishes the
    wildcard bind.
    """

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/actionable-alerts":
                try:
                    with urllib.request.urlopen(
                        "http://kube-prometheus-stack-alertmanager:9093/api/v2/alerts",
                        timeout=4,
                    ) as response:
                        alerts = json.load(response)
                    evidence = (
                        load_review_evidence()
                        if any(
                            a["labels"].get("alertname") == "KubeNodeNotReady"
                            and a["status"]["state"] == "active"
                            for a in alerts
                        )
                        else {}
                    )
                    body = actionable_metrics(alerts, evidence)
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    self.send_error(503, "Alertmanager data unavailable")
                    return
            elif self.path == "/metrics":
                with state.lock:
                    body = state.body
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        @override
        def log_message(self, _fmt: str, *_args: object) -> None:
            return

    wildcard = socket.inet_ntoa(struct.pack("!L", socket.INADDR_ANY))
    server = ThreadingHTTPServer((wildcard, port), Handler)
    server.serve_forever()


def workload_ref(target: Target) -> tuple[str, str | None]:
    """Resolve one target's workload kind and object name."""
    if target.get("deployment") and target.get("statefulset"):
        message = "ambiguous workload target"
        raise ValueError(message)
    if target.get("statefulset"):
        return "statefulsets", target["statefulset"]
    return "deployments", target.get("deployment")


def deployment_image(target: Target, timeout: int) -> str | None:
    """Read the deployed container image from the in-cluster workload API.

    Args:
        target: one catalog target record.
        timeout: the API timeout in seconds.

    Returns:
        The container's deployed image reference, or None when unreachable.

    """
    namespace = target.get("namespace")
    resource, name = workload_ref(target)
    container = target.get("container")
    if not (namespace and name and container):
        return None
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    with Path("/var/run/secrets/kubernetes.io/serviceaccount/token").open(encoding="utf-8") as h:
        token = h.read().strip()
    url = f"https://{host}:{port}/apis/apps/v1/namespaces/{namespace}/{resource}/{name}"
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
    )
    context = ssl.create_default_context(
        cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
    )
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        payload = json.load(response)
    for item in payload["spec"]["template"]["spec"]["containers"]:
        if item.get("name") == container:
            image: str | None = item.get("image")
            return image
    message = f"container {container} not found on {namespace}/{name}"
    raise ValueError(message)


def load_images(targets: Iterable[Target], timeout: int) -> dict[str, str | None]:
    """Collect the deployed image reference for each workload-backed target."""
    images: dict[str, str | None] = {}
    for target in targets:
        if not (target.get("deployment") or target.get("statefulset")):
            continue
        try:
            images[target["id"]] = deployment_image(target, timeout)
        except (
            OSError,
            urllib.error.URLError,
            ValueError,
            TypeError,
            KeyError,
            json.JSONDecodeError,
        ):
            images[target["id"]] = None
    return images


def refresh_once(state: State, targets: list[Target], timeout: int, interval: int) -> None:
    """Publish failures promptly and retry quota-blocked repositories once after reset."""
    blocked: set[str] = set()
    reset = 0

    def fetch(repo: str, seconds: int) -> list[Release]:
        nonlocal reset
        if blocked:
            blocked.add(repo)
            raise OSError
        try:
            try:
                return fetch_releases(repo, seconds)
            except http.client.IncompleteRead:
                return fetch_releases(repo, seconds)
        except urllib.error.HTTPError as error:
            if error.code in (403, 429) and error.headers.get("X-RateLimit-Remaining") == "0":
                blocked.add(repo)
                reset = int(error.headers.get("X-RateLimit-Reset", "0"))
            raise

    images = load_images(targets, timeout)
    samples = evaluate(targets, fetch, timeout, images)
    state.update(samples)
    delay = reset - time.time() + 10
    if blocked and 0 < delay < min(interval, 3700):
        time.sleep(delay)
        pending = [target for target in targets if target.get("github", "") in blocked]
        blocked.clear()
        retried = {row["app"]: row for row in evaluate(pending, fetch, timeout, images)}
        state.update(retried.get(row["app"], row) for row in samples)


def main() -> None:
    """Load the catalog and serve update-watch metrics forever."""
    catalog = os.environ.get("UPDATE_WATCH_CATALOG", "/etc/update-watch/targets.json")
    interval = int(os.environ.get("UPDATE_WATCH_INTERVAL_SECONDS", "21600"))
    timeout = int(os.environ.get("UPDATE_WATCH_TIMEOUT_SECONDS", "20"))
    port = int(os.environ.get("UPDATE_WATCH_PORT", "8080"))
    with Path(catalog).open(encoding="utf-8") as handle:
        targets: list[Target] = json.load(handle)
    state = State()

    def refresh() -> None:
        while True:
            refresh_once(state, targets, timeout, interval)
            time.sleep(interval)

    threading.Thread(target=refresh, daemon=True).start()
    serve(state, port)


if __name__ == "__main__":
    main()
