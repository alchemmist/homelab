"""Fetch and validate the live Prometheus scrape configuration against the registry."""

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "scrape_registry", ROOT / "scripts/otel-source-registry.py"
)
REGISTRY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REGISTRY)
NODES = ("socrat-0", "socrat-1", "socrat-2", "socrat-3")
INLINE_CREDENTIALS = {"password", "credentials", "bearer_token", "client_secret"}
ASSET_ROOTS = (
    "/etc/otel/source-auth/",
    "/var/run/secrets/kubernetes.io/serviceaccount/",
    "/etc/prometheus/certs/",
    "/etc/prometheus/secrets/",
)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def assets(value):
    result = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in INLINE_CREDENTIALS and item:
                msg = "Inline or masked credentials require explicit credential-file translation"
                raise ValueError(msg)
            if key.endswith("_file") and isinstance(item, str) and item:
                if not item.startswith(ASSET_ROOTS) or ".." in Path(item).parts:
                    msg = "Unsupported source file dependency requires explicit translation"
                    raise ValueError(msg)
                result.add(item)
            result.update(assets(item))
    elif isinstance(value, list):
        for item in value:
            result.update(assets(item))
    elif isinstance(value, str) and "<secret>" in value:
        msg = "A redacted placeholder cannot be used as live configuration"
        raise ValueError(msg)
    return result


def translate_authorization(job, monitors):
    translated = copy.deepcopy(job)
    references = []
    authorization = translated.get("authorization", {})
    if not authorization.get("credentials"):
        return translated, references
    parts = job["job_name"].split("/")
    if len(parts) != 4 or not parts[-1].isdigit():
        msg = "Inline authorization has no attributable monitor endpoint"
        raise ValueError(msg)
    monitor = monitors.get("/".join(parts[:-1]))
    if monitor is None:
        msg = "Authorization monitor was not inventoried"
        raise ValueError(msg)
    endpoints = monitor["spec"].get("endpoints", monitor["spec"].get("podMetricsEndpoints", []))
    if int(parts[-1]) >= len(endpoints):
        msg = "Authorization endpoint was not inventoried"
        raise ValueError(msg)
    endpoint = endpoints[int(parts[-1])]
    source = endpoint.get("authorization", {}).get("credentials") or endpoint.get(
        "bearerTokenSecret"
    )
    if not isinstance(source, dict):
        msg = "Inline authorization requires an explicit SecretKeySelector"
        raise ValueError(msg)
    namespace = monitor["metadata"]["namespace"]
    name, key = source.get("name", ""), source.get("key", "")
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", namespace)
        or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", name)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+", key)
        or key in {".", ".."}
        or source.get("optional")
    ):
        msg = "Invalid or optional authorization secret reference"
        raise ValueError(msg)
    expected_type = endpoint.get("authorization", {}).get("type", "Bearer")
    if authorization.get("type", "Bearer") != expected_type:
        msg = "Effective authorization type differs from monitor"
        raise ValueError(msg)
    if authorization.get("credentials_file"):
        msg = "Ambiguous authorization credential sources"
        raise ValueError(msg)
    authorization.pop("credentials")
    authorization["credentials_file"] = "/etc/otel/source-auth/" + "/".join((namespace, name, key))
    references.append(
        {
            "namespace": namespace,
            "secret": name,
            "key": key,
            "mountPath": authorization["credentials_file"],
        }
    )
    return translated, references


def escape_literals(value):
    if isinstance(value, dict):
        return {key: escape_literals(item) for key, item in value.items()}
    if isinstance(value, list):
        return [escape_literals(item) for item in value]
    if isinstance(value, str):
        return value.replace("$", "$$")
    return value


def refresh_api_targets(scrape):
    """Update only the owned keep rule in frozen native Collector bundles."""
    desired = yaml.safe_load((ROOT / "charts/prometheus/values.yaml").read_text())[
        "kube-prometheus-stack"
    ]["kubeApiServer"]["serviceMonitor"]["relabelings"][0]["regex"]
    result = copy.deepcopy(scrape)
    for job in result.get("scrape_configs", []):
        if (
            job.get("job_name")
            != "serviceMonitor/cattle-monitoring-system/kube-prometheus-stack-apiserver/0"
        ):
            continue
        rules = [
            r
            for r in job.get("relabel_configs", [])
            if r.get("action") == "keep" and r.get("source_labels") == ["__address__"]
        ]
        allowed_regexes = (r"10\.250\.0\.(1|3|5):6443", desired)
        if len(rules) != 1 or rules[0].get("regex") not in allowed_regexes:
            msg = "Unrecognized apiserver scrape keep rule"
            raise ValueError(msg)
        rules[0]["regex"] = desired
    return result


def retire_switcher_probe(scrape):
    """Drop only the frozen service probe for the decommissioned proxy."""
    result = copy.deepcopy(scrape)
    prefix = "serviceMonitor/cattle-monitoring-system/monitoring-service-probes/"
    for job in list(result.get("scrape_configs", [])):
        if job.get("job_name", "").startswith(prefix) and any(
            rule.get("target_label") == "service_id" and rule.get("replacement") == "model-switcher"
            for rule in job.get("relabel_configs", [])
        ):
            if job.get("params") != {
                "module": ["http_2xx"],
                "target": ["http://llm-switcher.llm.svc.cluster.local:8000/health"],
            }:
                msg = "Unreviewed model-switcher probe"
                raise ValueError(msg)
            result["scrape_configs"].remove(job)
    return result


def refresh_public_edge_probe(scrape):
    """Keep captured native scrape bundles aligned with the owned VPS probe."""
    targets = yaml.safe_load((ROOT / "charts/monitoring-k3s/values.yaml").read_text())[
        "serviceProbes"
    ]["targets"]
    tcp_targets = {
        t["id"]: t["url"]
        for t in targets
        if isinstance(t["id"], str) and t["id"] in {"edge-vps", "litellm-db", "umami-db"}
    }
    result = retire_switcher_probe(scrape)
    for job in result.get("scrape_configs", []):
        if not job.get("job_name", "").startswith(
            "serviceMonitor/cattle-monitoring-system/monitoring-service-probes/"
        ):
            continue
        identity = [
            rule.get("replacement")
            for rule in job.get("relabel_configs", [])
            if rule.get("target_label") == "service_id"
        ]
        if identity == ["lms"]:
            target = next(t for t in targets if t["id"] == "lms")
            params = job["params"]
            desired = {"module": [target["module"]], "target": [target["url"]]}
            legacy = {
                "module": ["http_2xx"],
                "target": ["http://lms.lms.svc.cluster.local:80/"],
            }
            if params not in (legacy, desired):
                msg = "Unrecognized LMS probe"
                raise ValueError(msg)
            job["params"] = desired
        if identity == ["status"]:
            if job.get("params", {}).get("module") != ["http_2xx"]:
                msg = "Unexpected status probe module"
                raise ValueError(msg)
            job["params"]["target"] = [next(t["url"] for t in targets if t["id"] == "status")]
        if len(identity) == 1 and identity[0] in tcp_targets:
            if job.get("params", {}).get("module") != ["tcp_connect"]:
                msg = "Unexpected catalog TCP probe module"
                raise ValueError(msg)
            job["params"]["target"] = [tcp_targets[identity[0]]]
    return refresh_api_targets(add_moscow_edge_probe(result))


def add_moscow_edge_probe(scrape):
    """Persist new public Moscow probe in otherwise frozen native scrape bundles."""
    result = copy.deepcopy(scrape)
    targets = yaml.safe_load((ROOT / "charts/monitoring-k3s/values.yaml").read_text())[
        "serviceProbes"
    ]["targets"]
    prefix = "serviceMonitor/cattle-monitoring-system/monitoring-service-probes/"

    def owns(job, identity) -> bool:
        return job.get("job_name", "").startswith(prefix) and any(
            r.get("target_label") == "service_id" and r.get("replacement") == identity
            for r in job.get("relabel_configs", [])
        )

    jobs = result.get("scrape_configs", [])
    existing = [j for j in jobs if owns(j, "edge-moscow")]
    source = [j for j in jobs if owns(j, "edge-vps")]
    if not source:
        return result
    if len(source) != 1 or len(existing) > 1:
        msg = "Ambiguous public edge scrape ownership"
        raise ValueError(msg)
    target = next(t for t in targets if t["id"] == "edge-moscow")
    if existing:
        if existing[0].get("params") != {
            "module": ["tcp_connect"],
            "target": [target["url"]],
        }:
            msg = "Moscow probe differs from owned catalog"
            raise ValueError(msg)
        return result
    job = copy.deepcopy(source[0])
    # Frozen bundles retain historical endpoint indices; catalog indices can collide.
    job["job_name"] = prefix + "edge-moscow"
    if any(j["job_name"] == job["job_name"] for j in jobs):
        msg = "Moscow scrape endpoint index collision"
        raise ValueError(msg)
    job["params"] = {"module": ["tcp_connect"], "target": [target["url"]]}
    for rule in job["relabel_configs"]:
        label = rule.get("target_label")
        if isinstance(label, str) and label in {"service_id", "service_group"}:
            rule["replacement"] = "edge-moscow"
    jobs.append(job)
    return result


def select_native_scrape_cost(scrape):
    """Limit only Grafana internal metrics and verified socrat-5 duplicate counters."""
    result = copy.deepcopy(scrape)
    prefix = "serviceMonitor/cattle-monitoring-system/kube-prometheus-stack-"
    for job in result["scrape_configs"]:
        if job["job_name"] == prefix + "grafana/0":
            job["scrape_interval"] = "15s"
        if job["job_name"] == prefix + "kubelet/0":
            rule = {
                "source_labels": ["instance", "__name__"],
                "regex": r"10\.250\.0\.41:10250;(apiserver|etcd)_request_duration_seconds_count",
                "action": "drop",
            }
            rules = job.setdefault("metric_relabel_configs", [])
            if not any(all(existing.get(k) == v for k, v in rule.items()) for existing in rules):
                rules.append(rule)
    return result


def add_logging_self_monitoring(scrape):
    """Add only the native owner's authenticated Loki target, idempotently."""
    result = copy.deepcopy(scrape)
    job = {
        "job_name": "otel-logging/loki",
        "scrape_interval": "5s",
        "scrape_timeout": "4s",
        "scheme": "https",
        "metrics_path": "/metrics",
        "tls_config": {
            "ca_file": "/etc/otel/tls/ca.crt",
            "cert_file": "/etc/otel/tls/client.crt",
            "key_file": "/etc/otel/tls/client.key",
            "server_name": "otel-loki.cattle-monitoring-system.svc",
            "insecure_skip_verify": False,
        },
        "static_configs": [
            {
                "targets": ["otel-loki.cattle-monitoring-system.svc:3100"],
                "labels": {"job": "otel-loki", "scrape_owner": "otel-cluster"},
            }
        ],
    }
    existing = [j for j in result["scrape_configs"] if j["job_name"] == job["job_name"]]
    if existing and existing != [job]:
        msg = "Conflicting Loki self-monitoring target"
        raise ValueError(msg)
    if not existing:
        result["scrape_configs"].append(job)
    return result


def add_service_path_scrape(scrape):
    """One native static DNS target per source; headless Services avoid VIP indirection."""
    result = copy.deepcopy(scrape)
    job = {
        "job_name": "socrat-service-path",
        "scrape_interval": "15s",
        "scrape_timeout": "4s",
        "static_configs": [
            {
                "targets": [f"service-path-{node}.automation.svc:9119"],
                "labels": {"source": node},
            }
            for node in ("socrat-3", "socrat-5")
        ],
    }
    existing = [j for j in result["scrape_configs"] if j["job_name"] == job["job_name"]]
    if existing and existing != [job]:
        msg = "Conflicting service path scrape owner"
        raise ValueError(msg)
    if not existing:
        result["scrape_configs"].append(job)
    return result


def add_pg_platform_scrape(scrape):
    result = copy.deepcopy(scrape)
    job = {
        "job_name": "postgres-platform",
        "scrape_interval": "15s",
        "scrape_timeout": "5s",
        "static_configs": [
            {
                "targets": [f"pg-{tier}-primary-metrics.postgres.svc:9187"],
                "labels": {"pg_cluster": f"pg-{tier}"},
            }
            for tier in ("common", "critical")
        ],
        "metric_relabel_configs": [
            {
                "source_labels": ["__name__"],
                "action": "keep",
                "regex": "cnpg_(collector_sync_replicas|pg_replication_streaming_replicas|pg_stat_replication_replay_lag_seconds|pg_replication_slots_pg_wal_lsn_diff)",
            }
        ],
    }
    existing = [x for x in result["scrape_configs"] if x["job_name"] == job["job_name"]]
    if existing and existing != [job]:
        msg = "Conflicting postgres-platform scrape job"
        raise ValueError(msg)
    if not existing:
        result["scrape_configs"].append(job)
    return result


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def append_local_translations(translated, group, outputs, nodes) -> None:
    """Bring one local job's targets onto the owning node's agent config."""
    for target in group:
        discovered = target.get("discoveredLabels", {})
        node = discovered.get("__meta_kubernetes_pod_node_name") or discovered.get(
            "__meta_kubernetes_node_name"
        )
        require(
            node in NODES and node not in nodes,
            "Node-exporter ownership is missing, unknown or duplicated",
        )
        nodes.add(node)
        local = {
            key: copy.deepcopy(value)
            for key, value in translated.items()
            if not key.endswith("_sd_configs") and key not in {"static_configs", "relabel_configs"}
        }
        local["static_configs"] = [
            {"targets": ["127.0.0.1:19100"], "labels": copy.deepcopy(target["labels"])}
        ]
        outputs[node]["scrape_configs"].append(local)


def distribute_source_pools(source, pools, monitors, contract, outputs, mounts):
    """Translate every source scrape config into the cutover-shaped outputs."""
    seen: set[object] = set()
    nodes: set[object] = set()
    for original in source.get("scrape_configs", []):
        pool = original["job_name"]
        require(pool not in seen, "Duplicate scrape pool")
        seen.add(pool)
        if pool not in pools:
            contract["excludedEmptyPools"].append(pool)
            continue
        group = pools[pool]
        jobs = {target["labels"].get("job") for target in group}
        if jobs <= REGISTRY.CLUSTER_JOBS:
            owner = "cluster"
        elif jobs <= REGISTRY.LOCAL_JOBS:
            owner = "node-agents"
        else:
            msg = "Unknown or mixed source ownership"
            raise ValueError(msg)
        translated, secret_keys = translate_authorization(original, monitors)
        for reference in secret_keys:
            if reference not in contract["requiredSecretKeys"]:
                contract["requiredSecretKeys"].append(reference)
        translated.update(scrape_interval="5s", scrape_timeout="4s")
        references: list[object] = assets(translated)
        mounts.update(references)
        record = {
            "pool": pool,
            "owner": owner,
            "targetCount": len(group),
            "originalConfigSHA256": fingerprint(original),
            "fileDependencies": sorted(references),
            "targetLabelSHA256": sorted(fingerprint(target["labels"]) for target in group),
        }
        if owner == "cluster":
            outputs["cluster"]["scrape_configs"].append(translated)
        else:
            require(
                all(
                    [
                        translated.get("scheme", "http") == "http",
                        not references,
                        not any(
                            key in translated
                            for key in (
                                "basic_auth",
                                "authorization",
                                "oauth2",
                                "tls_config",
                            )
                        ),
                    ]
                ),
                "Local exporter transport/authentication needs explicit compatibility review",
            )
            append_local_translations(translated, group, outputs, nodes)
            record["labelMode"] = (
                "legacy target labels retained as explicit compatibility aliases,"
                " not host-process runtime metadata"
            )
        contract["pools"].append(record)
    return nodes, seen


def compile_config(source, targets, monitors=None):
    monitors = {} if monitors is None else monitors
    active = targets["activeTargets"]
    require(
        all(
            [
                bool(active),
                all(target.get("health") == "up" for target in active),
            ]
        ),
        "A complete healthy target inventory is required",
    )
    pools: dict[object, list[object]] = {}
    for target in active:
        pools.setdefault(target["scrapePool"], []).append(target)
    global_config = copy.deepcopy(source.get("global", {}))
    global_config.pop("external_labels", None)
    global_config.pop("evaluation_interval", None)
    global_config.update(scrape_interval="5s", scrape_timeout="4s")
    outputs = {
        name: {"global": copy.deepcopy(global_config), "scrape_configs": []}
        for name in ("cluster", *NODES)
    }
    contract = {
        "schemaVersion": 1,
        "collectedAt": datetime.now(UTC).isoformat(),
        "productionModified": False,
        "readyForCutover": False,
        "sourceConfigSHA256": fingerprint(source),
        "sourceExternalLabelsSHA256": fingerprint(
            source.get("global", {}).get("external_labels", {})
        ),
        "pools": [],
        "excludedEmptyPools": [],
        "requiredFileMounts": [],
        "legacyTargetIdentityAliasesRequireAcceptance": True,
        "authFilesAndRBACRuntimeVerified": False,
        "receiverCompatibilityVerified": False,
        "secretAssetSynchronizationRuntimeVerified": False,
        "requiredSecretKeys": [],
    }
    mounts: set[object] = set(assets(global_config))
    nodes, seen = distribute_source_pools(source, pools, monitors, contract, outputs, mounts)
    require(
        not (set(pools) - seen),
        "Active targets are absent from the effective scrape configuration",
    )
    require(
        nodes == set(NODES),
        "Exactly one independent node source is required for every node",
    )
    require(
        outputs["cluster"]["scrape_configs"],
        "Cluster source inventory is empty",
    )
    contract["requiredFileMounts"] = sorted(mounts)
    contract["activeTargetCount"] = len(active)
    contract["loggingSelfMonitoring"] = {
        "job": "otel-logging/loki",
        "owner": "cluster",
        "usesExistingClusterTLSMount": True,
        "additionalSecretKeys": [],
        "intervalSeconds": 5,
        "timeoutSeconds": 4,
    }
    outputs["cluster"] = add_pg_platform_scrape(
        refresh_public_edge_probe(add_logging_self_monitoring(outputs["cluster"]))
    )
    outputs["cluster"] = select_native_scrape_cost(add_service_path_scrape(outputs["cluster"]))
    outputs = escape_literals(outputs)
    contract["dollarEscaping"] = (
        "literal Prometheus dollars escaped before Collector confmap resolution"
    )
    contract["outputSHA256"] = {name: fingerprint(document) for name, document in outputs.items()}
    return outputs, contract


def validation_config(value):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key.endswith("_file") and isinstance(item, str) and item:
                name = {
                    "ca_file": "ca.crt",
                    "cert_file": "client.crt",
                    "key_file": "client.key",
                }.get(key)
                result[key] = (
                    ("${env:OTEL_TLS_DIR}/" + name)
                    if name
                    else "${env:OTEL_VALIDATION_ASSET_DIR}/token"
                )
            else:
                result[key] = validation_config(item)
        return result
    if isinstance(value, list):
        return [validation_config(item) for item in value]
    return value


def main() -> int | None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-host", default="socrat-0")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        source_yaml = REGISTRY.PREFLIGHT.prometheus(
            args.ssh_host, REGISTRY.NAMESPACE, "status/config"
        )["yaml"]
        source = yaml.safe_load(source_yaml)
        targets = REGISTRY.PREFLIGHT.prometheus(args.ssh_host, REGISTRY.NAMESPACE, "targets")
        monitor_items = REGISTRY.PREFLIGHT.kube(
            args.ssh_host,
            REGISTRY.NAMESPACE,
            "get",
            "servicemonitors,podmonitors",
            "-A",
            "-o",
            "json",
        )["items"]
        monitors = {
            REGISTRY.monitor_key(
                item["kind"], item["metadata"]["namespace"], item["metadata"]["name"]
            ): item
            for item in monitor_items
        }
        outputs, contract = compile_config(source, targets, monitors)
        contract["sourceYAMLTextSHA256"] = hashlib.sha256(source_yaml.encode()).hexdigest()
        args.output.mkdir(mode=0o700, exist_ok=False)
        for name, document in outputs.items():
            with (args.output / (name + ".yaml")).open("x") as stream:
                yaml.safe_dump(document, stream, sort_keys=False)
            with (args.output / ("validation-" + name + ".yaml")).open("x") as stream:
                yaml.safe_dump(validation_config(document), stream, sort_keys=False)
        contract["schemaValidationUsesInertAuthAndCAFixtures"] = True
        with (args.output / "contract.json").open("x") as stream:
            json.dump(contract, stream, indent=2)
            stream.write("\n")
        print(
            json.dumps(
                {
                    "output": str(args.output),
                    "activeTargetCount": contract["activeTargetCount"],
                    "poolCount": len(contract["pools"]),
                    "fileMountCount": len(contract["requiredFileMounts"]),
                    "readyForCutover": False,
                },
                indent=2,
            )
        )
        return 0
    except yaml.YAMLError:
        print(
            "Effective configuration YAML could not be decoded; raw contents are not logged",
            file=sys.stderr,
        )
        return 1
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
