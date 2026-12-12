"""Run the telemetry real-source canary against explicit pinned artifacts.

WORKSPACE_ROOT is the root-owned parent for the private canary
workspaces; cleanup only ever removes a labelled child of this exact
directory. A canary identity is one reviewed name — "otel-canary-" plus
a 12 hex character suffix (CANARY_NAME_LENGTH). KUBECTL_TIMEOUT_SECONDS
is the kubectl budget for one canary API call. The inventory freshness,
collection and convergence budgets are expressed in seconds
(INVENTORY_MAX_AGE_SECONDS, COLLECTION_DEADLINE_SECONDS,
TARGET_MAX_AGE_SECONDS, STABLE_CONSECUTIVE_ROUNDS), and
CHILD_TERMINATE_SECONDS/CHILD_KILL_SECONDS bound the grace and force
budget for one canary child process. A Document is a decoded Prometheus
or Kubernetes document — the canary only ever reads — and a PathMap maps
a reviewed source mount path to the private staging file that replaces
it.
"""

import argparse
import base64
import hashlib
import json
import os
import socket
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from subprocess import Popen
from typing import IO, Final, NoReturn, cast

NAMESPACE: Final = "cattle-monitoring-system"
PROMETHEUS: Final = "kube-prometheus-stack-prometheus"
CERT_ROOT: Final = "/etc/prometheus/certs/"
WORKSPACE_ROOT: Final = "/var/tmp/otel-real-source-canary"
CANARY_NAME_LENGTH: Final = 24
KUBECTL_TIMEOUT_SECONDS: Final = 45
INVENTORY_MAX_AGE_SECONDS: Final = 900
COLLECTION_DEADLINE_SECONDS: Final = 150
TARGET_MAX_AGE_SECONDS: Final = 15
STABLE_CONSECUTIVE_ROUNDS: Final = 3
CHILD_TERMINATE_SECONDS: Final = 10
CHILD_KILL_SECONDS: Final = 5

Document = dict[str, object]
PathMap = dict[str, str]


def fingerprint(value: object) -> str:
    """Hash a JSON document so label sets and bundles can be compared safely."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def kube(*arguments: str, document: object = None) -> str:
    """Run one kubectl call; only the exit status is ever reported."""
    result = subprocess.run(
        ["kubectl", "-n", NAMESPACE, *arguments],
        input=json.dumps(document) if document is not None else None,
        capture_output=True,
        text=True,
        timeout=KUBECTL_TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode:
        msg = "Canary Kubernetes operation failed; response bodies are not logged"
        raise RuntimeError(msg)
    return result.stdout


def prometheus(endpoint: str) -> Document:
    """Read one production Prometheus API payload through the API proxy."""
    path = (
        "/api/v1/namespaces/"
        + NAMESPACE
        + "/services/http:"
        + PROMETHEUS
        + ":9090/proxy/api/v1/"
        + endpoint
    )
    data = cast("Document", json.loads(kube("get", "--raw", path)))
    if data.get("status") != "success":
        msg = "Production read-only Prometheus inventory failed"
        raise ValueError(msg)
    return cast("Document", data["data"])


def free_port() -> int:
    """Reserve an ephemeral loopback port for the private canary listener."""
    with socket.socket() as handle:
        handle.bind(("127.0.0.1", 0))
        return int(handle.getsockname()[1])


def rewrite_assets(value: object, paths: PathMap, kubeconfig: Path) -> object:
    """Swap every reviewed source asset for its private staging copy.

    Discovery sections that already carry their own authentication are refused
    rather than rewritten, because silently replacing them would move live
    credentials into a path the canary owns.
    """
    if isinstance(value, dict):
        result = {key: rewrite_assets(item, paths, kubeconfig) for key, item in value.items()}
        for discovery in cast("list[Document]", result.get("kubernetes_sd_configs", [])):
            if (
                discovery.get("api_server")
                or discovery.get("kubeconfig_file")
                or discovery.get("authorization")
            ):
                msg = "Unexpected discovery authentication requires explicit review"
                raise ValueError(msg)
            discovery["kubeconfig_file"] = str(kubeconfig)
        return result
    if isinstance(value, list):
        return [rewrite_assets(item, paths, kubeconfig) for item in value]
    return paths.get(value, value) if isinstance(value, str) else value


def expected_targets(targets: Document, pools: set[str]) -> set[str]:
    """Fingerprint the healthy targets the canary must reproduce exactly."""
    active = cast("list[Document]", targets["activeTargets"])
    selected = [target for target in active if target["scrapePool"] in pools]
    if not selected or any(target["health"] != "up" for target in selected):
        msg = "Selected sources must be healthy before canary collection"
        raise ValueError(msg)
    identities = [
        fingerprint({**cast("Document", target["labels"]), "__name__": "up"}) for target in selected
    ]
    if len(set(identities)) != len(identities):
        msg = "Duplicate source target label sets"
        raise ValueError(msg)
    return set(identities)


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def fail(message: str) -> None:
    """Abort the private canary run with RuntimeError."""
    raise RuntimeError(message)


def cleanup_workspace(workspace: Path) -> None:
    """Delete a labelled canary workspace, refusing anything not owned by it."""
    require(
        all(
            [
                os.geteuid() == 0,
                not workspace.is_symlink(),
                workspace.resolve().parent == Path(WORKSPACE_ROOT),
            ]
        ),
        "Cleanup requires an owned private canary workspace",
    )
    manifest = workspace / "cleanup.json"
    if not manifest.exists():
        return
    name = str(cast("Document", json.loads(manifest.read_text()))["name"])
    require(
        all(
            [
                name.startswith("otel-canary-"),
                len(name) == CANARY_NAME_LENGTH,
                all(c in "0123456789abcdef" for c in name[12:]),
            ]
        ),
        "Invalid canary cleanup identity",
    )
    failed = False
    try:
        for kind in ["clusterrolebinding", "clusterrole", "serviceaccount"]:
            try:
                listed = cast(
                    "Document",
                    json.loads(
                        kube(
                            "get",
                            kind,
                            "-l",
                            "homelab.alchemmist.xyz/canary=" + name,
                            "-o",
                            "json",
                        )
                    ),
                )
                objects = cast("list[Document]", listed["items"])
                for obj in objects:
                    metadata = cast("Document", obj["metadata"])
                    require(
                        all(
                            [
                                metadata["name"] == name,
                                cast("Document", metadata.get("labels", {})).get(
                                    "homelab.alchemmist.xyz/canary"
                                )
                                == name,
                            ]
                        ),
                        "Unexpected canary ownership",
                    )
                    kube("delete", kind, name, "--wait=true", "--timeout=15s")
            except (RuntimeError, subprocess.TimeoutExpired):
                failed = True
    finally:
        directory = workspace / "credentials"
        if directory.exists():
            require(
                not directory.is_symlink(),
                "Credential cleanup refuses symlinks",
            )
            for path in directory.iterdir():
                require(
                    all([not path.is_symlink(), path.is_file()]),
                    "Credential cleanup refuses non-regular files",
                )
                path.unlink()
    if failed:
        msg = "Temporary discovery RBAC cleanup incomplete"
        raise RuntimeError(msg)


def teardown_canary(
    children: list[Popen[bytes]],
    logs: list[IO[bytes]],
    created: list[str],
    name: str,
    credentials: Path,
) -> bool:
    """Stop the canary processes, drop the RBAC objects and clear credentials."""
    for child in reversed(children):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=CHILD_TERMINATE_SECONDS)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=CHILD_KILL_SECONDS)
    for log in logs:
        log.close()
    cleanup_succeeded = True
    for kind in reversed(created):
        try:
            kube("delete", kind.lower(), name, "--wait=true", "--timeout=15s")
        except (RuntimeError, subprocess.TimeoutExpired):
            cleanup_succeeded = False
    for path in credentials.iterdir():
        path.unlink()
    return cleanup_succeeded


def materialize_source_credentials(contract: Document, credentials: Path) -> PathMap:
    """Write every reviewed secret and TLS asset into the private canary workspace."""
    paths: PathMap = {}
    secret_keys = cast("list[Document]", contract["requiredSecretKeys"])
    for index, reference in enumerate(secret_keys):
        response = subprocess.run(
            [
                "kubectl",
                "-n",
                str(reference["namespace"]),
                "get",
                "secret",
                str(reference["secret"]),
                "-o",
                "json",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        secret = cast("dict[str, str]", cast("Document", json.loads(response.stdout))["data"])
        path = credentials / ("source-" + str(index))
        encoded = secret[str(reference["key"])]
        path.write_bytes(base64.b64decode(encoded, validate=True))
        paths[str(reference["mountPath"])] = str(path)
    pods = json.loads(kube("get", "pods", "-l", "app.kubernetes.io/name=prometheus", "-o", "json"))[
        "items"
    ]
    require(
        len(pods) == 1,
        "Exactly one existing production Prometheus pod is required",
    )
    pod_spec = cast("Document", pods[0]["spec"])
    volumes = cast("list[Document]", pod_spec["volumes"])
    volume = next(v for v in volumes if v["name"] == "tls-assets")
    certs: dict[str, str] = {}
    projected = cast("list[Document]", cast("Document", volume["projected"])["sources"])
    for source in projected:
        require(
            all([set(source) == {"secret"}, not cast("Document", source["secret"]).get("items")]),
            "Unsupported TLS asset projection",
        )
        secret_name = cast("Document", source["secret"])["name"]
        secret = cast(
            "dict[str, str]",
            cast(
                "Document",
                json.loads(
                    kube("get", "secret", str(secret_name), "-o", "json"),
                ),
            )["data"],
        )
        require(
            not (set(certs) & set(secret)),
            "Ambiguous TLS asset projection",
        )
        certs.update(secret)
    file_mounts = cast("list[str]", contract["requiredFileMounts"])
    for index, asset in enumerate(file_mounts):
        if asset in paths:
            continue
        require(
            all([asset.startswith(CERT_ROOT), Path(asset).name in certs]),
            "Unresolved file dependency",
        )
        path = credentials / ("ca-" + str(index))
        path.write_bytes(base64.b64decode(certs[Path(asset).name], validate=True))
        paths[asset] = str(path)
    return paths


def await_stable_targets(
    context: ssl.SSLContext, port: int, children: list[Popen[bytes]], expected: set[str]
) -> tuple[dict[str, str], list[float], int]:
    """Poll the canary until its targets match the expected inventory for three rounds."""
    started = time.monotonic()
    consecutive = 0
    observed = {}
    ages = []
    while time.monotonic() - started < COLLECTION_DEADLINE_SECONDS:
        if any(process.poll() is not None for process in children):
            fail("Canary native service stopped; inspect private logs")
        try:
            expression = urllib.parse.urlencode({"query": "up"})
            with urllib.request.urlopen(
                "https://127.0.0.1:" + str(port) + "/api/v1/query?" + expression,
                context=context,
                timeout=5,
            ) as response:
                vector = json.load(response)["data"]["result"]
            observed = {fingerprint(point["metric"]): point["value"][1] for point in vector}
            age_query = urllib.parse.urlencode({"query": "time() - timestamp(up)"})
            with urllib.request.urlopen(
                "https://127.0.0.1:" + str(port) + "/api/v1/query?" + age_query,
                context=context,
                timeout=5,
            ) as response:
                ages = [float(point["value"][1]) for point in json.load(response)["data"]["result"]]
            healthy = (
                set(observed) == expected
                and all(value == "1" for value in observed.values())
                and len(ages) == len(expected)
                and all(0 <= age < TARGET_MAX_AGE_SECONDS for age in ages)
            )
            consecutive = consecutive + 1 if healthy else 0
            if consecutive >= STABLE_CONSECUTIVE_ROUNDS:
                break
        except (OSError, ValueError, KeyError):
            consecutive = 0
        time.sleep(5)
    return observed, ages, consecutive


def run(args: argparse.Namespace) -> Document:
    """Stage, run and verify one private real-source canary attempt."""
    require(
        os.geteuid() == 0,
        "Private host canary staging requires the authorized root controller",
    )
    contract = cast("Document", json.loads((args.bundle / "contract.json").read_text()))
    collected = datetime.fromisoformat(str(contract["collectedAt"]))
    age = (datetime.now(UTC) - collected).total_seconds()
    require(
        0 <= age <= INVENTORY_MAX_AGE_SECONDS,
        "Scrape inventory is stale or future-dated",
    )
    scrape = cast("Document", json.loads((args.bundle / "cluster.json").read_text()))
    require(
        fingerprint(scrape) == cast("Document", contract["outputSHA256"])["cluster"],
        "Scrape bundle fingerprint differs",
    )
    current = str(prometheus("status/config")["yaml"])
    require(
        hashlib.sha256(current.encode()).hexdigest() == contract["sourceYAMLTextSHA256"],
        "Production source configuration changed after translation",
    )
    fs = os.statvfs("/var/lib/rancher/k3s/storage")
    memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    require(
        all(
            [
                fs.f_bavail >= max(30 * 2**30 / fs.f_frsize, fs.f_blocks * 0.2),
                int(memory["MemAvailable"].split()[0]) * 1024 >= 4 * 2**30,
            ]
        ),
        "Canary resource reserve is insufficient",
    )
    scrape_jobs = cast("list[Document]", scrape["scrape_configs"])
    pools = {str(job["job_name"]) for job in scrape_jobs}
    expected = expected_targets(prometheus("targets"), pools)
    args.workspace.mkdir(mode=0o700, exist_ok=False)
    credentials = args.workspace / "credentials"
    credentials.mkdir(mode=0o700)
    name = "otel-canary-" + uuid.uuid4().hex[:12]
    labels = {"homelab.alchemmist.xyz/canary": name}
    (args.workspace / "cleanup.json").write_text(json.dumps({"name": name}))
    role = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRole",
        "metadata": {"name": name, "labels": labels},
        "rules": [
            {
                "apiGroups": [""],
                "resources": ["nodes", "services", "endpoints", "pods", "namespaces"],
                "verbs": ["get", "list", "watch"],
            },
            {
                "apiGroups": ["discovery.k8s.io"],
                "resources": ["endpointslices"],
                "verbs": ["get", "list", "watch"],
            },
        ],
    }
    binding = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRoleBinding",
        "metadata": {"name": name, "labels": labels},
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": "ClusterRole",
            "name": name,
        },
        "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": NAMESPACE}],
    }
    sa = {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
    }
    created = []
    children = []
    logs = []
    cleanup_succeeded = True
    result = None
    try:
        for resource in [sa, role, binding]:
            kube("create", "-f", "-", document=resource)
            created.append(str(cast("Document", resource)["kind"]))
        token = kube("create", "token", name, "--duration=10m").strip()
        ca = json.loads(kube("get", "configmap", "kube-root-ca.crt", "-o", "json"))["data"][
            "ca.crt"
        ]
        (credentials / "kubernetes-ca.crt").write_text(ca)
        kubeconfig = credentials / "kubeconfig.yaml"
        kubeconfig.write_text(
            json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "Config",
                    "clusters": [
                        {
                            "name": "canary",
                            "cluster": {
                                "server": "https://127.0.0.1:6443",
                                "certificate-authority": str(credentials / "kubernetes-ca.crt"),
                            },
                        }
                    ],
                    "users": [{"name": "canary", "user": {"token": token}}],
                    "contexts": [
                        {
                            "name": "canary",
                            "context": {"cluster": "canary", "user": "canary"},
                        }
                    ],
                    "current-context": "canary",
                }
            )
        )
        paths = materialize_source_credentials(contract, credentials)
        for path in credentials.iterdir():
            path.chmod(0o600)
        translated = rewrite_assets(scrape, paths, kubeconfig)
        (args.workspace / "scrape.yaml").write_text(json.dumps(translated))
        port = free_port()
        tls = {
            "cert_file": str(args.tls / "server.crt"),
            "key_file": str(args.tls / "server.key"),
            "client_ca_file": str(args.tls / "ca.crt"),
            "client_auth_type": "RequireAndVerifyClientCert",
        }
        (args.workspace / "web.yaml").write_text(json.dumps({"tls_server_config": tls}))
        (args.workspace / "prometheus.yaml").write_text(
            json.dumps(
                {
                    "global": {"evaluation_interval": "5s"},
                    "scrape_configs": [],
                    "storage": {"tsdb": {"out_of_order_time_window": "30m"}},
                    "otlp": {
                        "translation_strategy": "NoTranslation",
                        "promote_scope_metadata": False,
                    },
                }
            )
        )
        environment = {
            **os.environ,
            "OTEL_TLS_DIR": str(args.tls),
            "OTEL_STORAGE_DIR": str(args.workspace / "queues"),
            "OTEL_BIND_IP": "127.0.0.1",
            "OTEL_METRICS_ENDPOINT": "https://127.0.0.1:" + str(port) + "/api/v1/otlp",
        }
        collector = json.loads(args.config.read_text())
        collector["receivers"] = {
            "prometheus": {"trim_metric_suffixes": False, "config": translated}
        }
        collector["processors"] = {
            key: collector["processors"][key] for key in ["memory_limiter", "batch/metrics"]
        }
        collector["exporters"] = {"otlp_http/metrics": collector["exporters"]["otlp_http/metrics"]}
        collector["extensions"] = {"file_storage": collector["extensions"]["file_storage"]}
        collector["service"] = {
            "extensions": ["file_storage"],
            "telemetry": {"metrics": {"level": "none"}},
            "pipelines": {
                "metrics": {
                    "receivers": ["prometheus"],
                    "processors": ["memory_limiter", "batch/metrics"],
                    "exporters": ["otlp_http/metrics"],
                }
            },
        }
        (args.workspace / "collector.json").write_text(json.dumps(collector))
        commands = [
            (
                "prometheus",
                [
                    str(args.prometheus),
                    "--config.file=" + str(args.workspace / "prometheus.yaml"),
                    "--storage.tsdb.path=" + str(args.workspace / "tsdb"),
                    "--storage.tsdb.retention.time=2h",
                    "--storage.tsdb.retention.size=2GB",
                    "--web.listen-address=127.0.0.1:" + str(port),
                    "--web.config.file=" + str(args.workspace / "web.yaml"),
                    "--web.enable-otlp-receiver",
                ],
            ),
            (
                "collector",
                [
                    str(args.binary),
                    "--config=" + str(args.workspace / "collector.json"),
                ],
            ),
        ]
        for label, command in commands:
            log = (args.workspace / (label + ".log")).open("x")
            logs.append(log)
            children.append(
                subprocess.Popen(
                    command,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
        context = ssl.create_default_context(cafile=str(args.tls / "ca.crt"))
        context.load_cert_chain(str(args.tls / "client.crt"), str(args.tls / "client.key"))
        started = time.monotonic()
        observed, ages, consecutive = await_stable_targets(context, port, children, expected)
        if consecutive < STABLE_CONSECUTIVE_ROUNDS:
            (args.workspace / "failure-summary.json").write_text(
                json.dumps(
                    {
                        "expectedTargets": len(expected),
                        "observedTargets": len(observed),
                        "matchingTargetLabelSets": len(set(observed) & expected),
                        "upValues": {
                            value: list(observed.values()).count(value)
                            for value in set(observed.values())
                        },
                    }
                )
            )
            fail(
                "Real-source target labels, authorization or availability differ;"
                " raw responses are not logged"
            )
        collector_log = (args.workspace / "collector.log").read_text()
        rejected = {
            key: collector_log.count(marker)
            for key, marker in {
                "droppedExportBatches": "Exporting failed. Dropping data.",
                "memoryRefusals": "Refusing data.",
                "failedScrapeCommits": "Scrape commit failed",
            }.items()
        }
        if any(rejected.values()):
            (args.workspace / "failure-summary.json").write_text(json.dumps(rejected))
            msg = "Source canary observed refused or dropped data; capacity is not accepted"
            raise RuntimeError(msg)
        cgroup = next(
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        cgroup_path = Path("/sys/fs/cgroup") / cgroup.lstrip("/")
        memory_peak = int((cgroup_path / "memory.peak").read_text())
        memory_max = int((cgroup_path / "memory.max").read_text())
        result = {
            "schemaVersion": 1,
            "observedAt": datetime.now(UTC).isoformat(),
            "scope": "real cluster metrics only; independent host sources excluded",
            "productionModified": False,
            "temporaryDiscoveryRBACCreated": True,
            "productionDeployed": False,
            "expectedTargetCount": len(expected),
            "healthyTargetCount": len(observed),
            "upTargetLabelSetsEquivalent": True,
            "authFileReferenceCountVerified": len(
                cast("list[object]", contract["requiredSecretKeys"])
            ),
            "discoveryUsesDedicatedShortLivedServiceAccount": True,
            "elapsedSeconds": round(time.monotonic() - started, 3),
            "privateLoopbackAuthenticatedTLS": True,
            "outOfOrderWindow": "30m",
            "rejections": rejected,
            "maximumUpAgeSeconds": round(max(ages), 3),
            "aggregateCgroupMemoryPeakBytes": memory_peak,
            "aggregateCgroupMemoryLimitBytes": memory_max,
            "pipeline": (
                "native prometheusreceiver -> native OTLP exporter -> native "
                "Prometheus OTLP receiver"
            ),
            "credentialValuesIncludedInReport": False,
            "allMetricFamiliesAndRulesVerified": False,
            "readyForCutover": False,
        }
    finally:
        cleanup_succeeded = teardown_canary(children, logs, created, name, credentials) and (
            cleanup_succeeded
        )
    if not cleanup_succeeded:
        fail("Temporary canary RBAC cleanup failed; inspect the retained private run")
    result["temporaryCredentialsRemoved"] = True
    result["temporaryRBACRemoved"] = True
    (args.workspace / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main() -> None:
    """Parse the explicit artifact paths and print one redacted summary."""
    parser = argparse.ArgumentParser()
    names = ["binary", "prometheus", "config", "bundle", "tls", "workspace"]
    for name in names:
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--cleanup-workspace", type=Path)
    args = parser.parse_args()
    os.umask(0o077)

    def refuse_missing_artifacts() -> NoReturn:
        """Refuse a canary run without the explicitly reviewed source assets."""
        msg = "Explicit canary artifacts are required"
        raise ValueError(msg)

    try:
        if args.cleanup_workspace:
            cleanup_workspace(args.cleanup_workspace)
            return
        if any(getattr(args, name) is None for name in names):
            refuse_missing_artifacts()
        print(json.dumps(run(args), indent=2))
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        msg_0 = (
            "Real-source canary failed; sensitive responses are not printed. "
            "Inspect the private root-owned run artifacts."
        )
        raise SystemExit(msg_0) from None


if __name__ == "__main__":
    main()
