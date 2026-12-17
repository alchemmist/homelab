"""Exactly the same 78 resources, split between five single-service Applications."""

import copy
import hashlib
import json
import subprocess
from functools import cache
from pathlib import Path
from typing import TypedDict, cast
from unittest.mock import patch

import pytest
import yaml

from tests.support.portable_placement import collector_affinity, home_affinity

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_RESOURCE_COUNT = 78
OTEL_COLLECTOR_IMAGE = (
    "docker.io/otel/opentelemetry-collector-contrib"
    "@sha256:ac0bb9cdc844b55d2fd2655d03e596243787d6a8c52dd408b1dc96dd1bd372ee"
)
SOFTWARE_UPDATE_CONFIG_SHA256 = "db9921b7fe480086f1378726a72c2159cababf78c4cc45eb9ad8e2f212698067"
JOB_FAILURES_KEY = (
    "PrometheusRule/cattle-monitoring-system/kube-prometheus-stack-homelab-job-failures"
)
COMPONENTS = (
    "prometheus",
    "alertmanager",
    "prometheus-operator",
    "node-exporter",
    "kube-state-metrics",
)
CLUSTER = {
    "CustomResourceDefinition",
    "ClusterRole",
    "ClusterRoleBinding",
    "MutatingWebhookConfiguration",
    "ValidatingWebhookConfiguration",
}


def _explicit_value(loader: yaml.loader.SafeLoader, node: yaml.ScalarNode) -> str:
    """Construct one explicit YAML value as its scalar text."""
    return loader.construct_scalar(node)


yaml.SafeLoader.add_constructor("tag:yaml.org,2002:value", _explicit_value)


class _Metadata(TypedDict):
    name: str


class _Probe(TypedDict):
    exec: dict[str, list[str]]


class _Container(TypedDict, total=False):
    name: str
    image: str
    args: list[str]
    securityContext: dict[str, object]
    ports: list[dict[str, object]]
    volumeMounts: list[dict[str, object]]
    readinessProbe: _Probe


class _Spec(TypedDict, total=False):
    storage: dict[str, dict[str, object]]
    retention: str
    nodeSelector: dict[str, str]
    containers: list[_Container]
    type: str
    podMetadata: dict[str, dict[str, str]]
    volumes: list[dict[str, object]]
    groups: list[dict[str, object]]
    endpoints: list[dict[str, object]]
    template: dict[str, object]
    thanos: dict[str, object]


class _RenderedDoc(TypedDict, total=False):
    kind: str
    metadata: _Metadata
    data: dict[str, str]
    spec: _Spec


@cache
def render(name: str) -> list[_RenderedDoc]:
    """Test behavior for render."""
    text = subprocess.check_output(
        [
            "helm",
            "template",
            "kube-prometheus-stack",
            str(ROOT / "charts" / name),
            "-n",
            "cattle-monitoring-system",
            "--include-crds",
        ],
        text=True,
    )
    return [
        d
        for d in yaml.safe_load_all(text)
        if d and not (d["metadata"].get("annotations") or {}).get("helm.sh/hook")
    ]


def key(d: _RenderedDoc) -> str:
    """Test behavior for key."""
    return "/".join(
        [
            d["kind"],
            ""
            if d["kind"] in CLUSTER
            else str(d["metadata"].get("namespace", "cattle-monitoring-system")),
            d["metadata"]["name"],
        ]
    )


def software_update_extension(document: _RenderedDoc) -> None:
    """Review the one additive receiver without refreshing any handoff hash."""
    assert document == {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "software-update-otel", "namespace": "cattle-monitoring-system"},
        "data": {"collector.yaml": document["data"]["collector.yaml"]},
    }
    overlay = yaml.safe_load(document["data"]["collector.yaml"])
    branch = {
        "exporters": overlay.pop("exporters"),
        "processors": overlay.pop("processors"),
        "pipeline": overlay["service"]["pipelines"].pop("metrics/shadow_canary"),
    }
    assert (
        hashlib.sha256(
            json.dumps(branch, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == "6aed55a93ca47a2b30d68dd482a6dccb989e874b052114881e66362ad9b54217"
    )
    assert overlay == {
        "receivers": {
            "prometheus/software_updates": {
                "config": {
                    "scrape_configs": [
                        {
                            "job_name": "monitoring-update-watch",
                            "scrape_interval": "60s",
                            "scrape_timeout": "10s",
                            "static_configs": [
                                {
                                    "targets": [
                                        "monitoring-update-watch.cattle-monitoring-system.svc.cluster.local:8080"
                                    ],
                                    "labels": {
                                        "namespace": "cattle-monitoring-system",
                                        "service": "monitoring-update-watch",
                                    },
                                }
                            ],
                        },
                        {
                            "job_name": "socrat-actionable-alerts",
                            "metrics_path": "/actionable-alerts",
                            "scrape_interval": "30s",
                            "scrape_timeout": "8s",
                            "static_configs": [
                                {
                                    "targets": [
                                        "monitoring-update-watch.cattle-monitoring-system.svc.cluster.local:8080"
                                    ],
                                    "labels": {
                                        "namespace": "cattle-monitoring-system",
                                        "service": "monitoring-update-watch",
                                    },
                                }
                            ],
                        },
                        {
                            "job_name": "rabbitmq-certificates",
                            "scrape_interval": "60s",
                            "static_configs": [{"targets": ["cert-manager.cert-manager.svc:9402"]}],
                            "metric_relabel_configs": [
                                {
                                    "source_labels": ["__name__", "namespace", "name"],
                                    "action": "keep",
                                    "regex": (
                                        "certmanager_certificate_expiration_timestamp_seconds;"
                                        "rabbitmq;rabbitmq-(ca|common|critical)(-ui)?"
                                    ),
                                }
                            ],
                        },
                        {
                            "job_name": "rabbitmq-common",
                            "scrape_interval": "30s",
                            "static_configs": [
                                {
                                    "targets": ["rabbitmq-common-metrics.rabbitmq.svc:9108"],
                                    "labels": {"rabbitmq_tier": "common"},
                                }
                            ],
                        },
                        {
                            "job_name": "redis-fleet",
                            "scrape_interval": "15s",
                            "static_configs": [
                                {"targets": ["redis-common-metrics.redis.svc:9121"]}
                            ],
                            "metric_relabel_configs": [
                                {
                                    "source_labels": ["__name__"],
                                    "action": "keep",
                                    "regex": (
                                        "redis_(up|commands_processed_total|"
                                        "keyspace_(hits|misses)_total|"
                                        "memory_(used|max)_bytes|"
                                        "master_repl_offset|"
                                        "connected_slave_offset_bytes|connected_slaves)"
                                    ),
                                }
                            ],
                        },
                        {
                            "job_name": "mariadb-fleet-0",
                            "scrape_interval": "15s",
                            "metrics_path": "/probe",
                            "params": {
                                "target": [
                                    "mariadb-common-0.mariadb-common-internal"
                                    ".mariadb.svc.cluster.local:3306"
                                ]
                            },
                            "static_configs": [
                                {"targets": ["mariadb-common-metrics.mariadb.svc:9104"]}
                            ],
                            "metric_relabel_configs": [
                                {
                                    "source_labels": ["__name__"],
                                    "action": "keep",
                                    "regex": (
                                        "mysql_(up|global_variables_read_only|"
                                        "global_status_(questions|slow_queries|"
                                        "innodb_buffer_pool_read_requests|"
                                        "innodb_buffer_pool_reads)|"
                                        "slave_status_(seconds_behind_master|"
                                        "slave_io_running|slave_sql_running))"
                                    ),
                                }
                            ],
                        },
                        {
                            "job_name": "mariadb-fleet-1",
                            "scrape_interval": "15s",
                            "metrics_path": "/probe",
                            "params": {
                                "target": [
                                    "mariadb-common-1.mariadb-common-internal"
                                    ".mariadb.svc.cluster.local:3306"
                                ]
                            },
                            "static_configs": [
                                {"targets": ["mariadb-common-metrics.mariadb.svc:9104"]}
                            ],
                            "metric_relabel_configs": [
                                {
                                    "source_labels": ["__name__"],
                                    "action": "keep",
                                    "regex": (
                                        "mysql_(up|global_variables_read_only|"
                                        "global_status_(questions|slow_queries|"
                                        "innodb_buffer_pool_read_requests|"
                                        "innodb_buffer_pool_reads)|"
                                        "slave_status_(seconds_behind_master|"
                                        "slave_io_running|slave_sql_running))"
                                    ),
                                }
                            ],
                        },
                    ]
                }
            }
        },
        "service": {
            "pipelines": {
                "metrics": {"receivers": ["prometheus", "otlp", "prometheus/software_updates"]}
            }
        },
    }, "Software update receiver scope changed"


def _saturation_patch(document: _RenderedDoc) -> "dict[str, object]":
    """Restore the one replaced upstream node saturation rule for comparison.

    The rule is reinserted from the frozen handoff fixture with the
    upstream rule restored.
    """
    result = copy.deepcopy(document)
    (group,) = result["spec"]["groups"]
    rules = cast("list[dict[str, object]]", group["rules"])
    assert not any(rule.get("alert") == "NodeSystemSaturation" for rule in rules)
    rules.insert(
        17, json.loads((ROOT / "tests/fixtures/upstream-node-saturation.json").read_text())
    )
    group["rules"] = rules
    return cast("dict[str, object]", result)


def _apps_patch(document: _RenderedDoc) -> "dict[str, object]":
    """Undo just the retired upstream apps rule for comparison."""
    result = copy.deepcopy(document)
    (group,) = result["spec"]["groups"]
    assert group["name"] == "kubernetes-apps"
    rules = cast("list[dict[str, object]]", group["rules"])
    assert not any(rule.get("alert") == "KubeJobFailed" for rule in rules)
    rules.insert(
        13,
        {
            "alert": "KubeJobFailed",
            "expr": 'kube_job_failed{job="kube-state-metrics", namespace=~".*"}  > 0',
            "for": "15m",
            "labels": {"severity": "warning"},
            "annotations": {
                "description": (
                    "Job {{ $labels.namespace }}/{{ $labels.job_name }} failed to complete. "
                    "Removing failed job after investigation should clear this alert on "
                    "cluster {{ $labels.cluster }}."
                ),
                "runbook_url": (
                    "https://runbooks.prometheus-operator.dev/runbooks/kubernetes/kubejobfailed"
                ),
                "summary": "Job failed to complete.",
            },
        },
    )
    group["rules"] = rules
    return cast("dict[str, object]", result)


def _monitor_patch(spec: _Spec) -> None:
    """Reverse the verified apiserver relabeling address delta."""
    (endpoint,) = spec["endpoints"]
    (rule,) = cast("list[dict[str, object]]", endpoint["relabelings"])
    assert rule["regex"] == r"10\.250\.0\.(1|3|41):6443"
    rule["regex"] = r"10\.250\.0\.(1|3|5):6443"


def _placement_patch(spec: _Spec, kind: str, name: str) -> None:
    """Reverse the reviewed node placement overrides for stateful monitors."""
    pod = (
        cast("dict[str, object]", spec)
        if kind == "Alertmanager"
        else cast("dict[str, object]", spec["template"]["spec"])
    )
    selectors = cast("dict[str, str]", pod["nodeSelector"])
    assert selectors == {"kubernetes.io/os": "linux"}
    if name == "kube-prometheus-stack-kube-state-metrics":
        assert pod.pop("affinity") == collector_affinity()
    elif kind == "Deployment":
        assert pod.pop("affinity") == home_affinity()
    if name == "kube-prometheus-stack-kube-state-metrics":
        selectors.clear()
    selectors["kubernetes.io/hostname"] = "socrat-1"


def _shipper_patch(document: _RenderedDoc) -> "dict[str, object]":
    """Reverse the verified shipper and S5 retention changes (2948f0e2, 71bec42d4)."""
    result = copy.deepcopy(document)
    reviewed = result["spec"]
    assert reviewed["nodeSelector"]["kubernetes.io/hostname"] == "socrat-5"
    assert reviewed["retention"] == "48h"
    reviewed["retention"] = "12h"
    reviewed["nodeSelector"]["kubernetes.io/hostname"] = "socrat-0"
    claim = reviewed["storage"]["volumeClaimTemplate"]
    assert claim.pop("metadata") == {"name": "metrics-s5-tsdb"}
    shipper = reviewed["thanos"]
    assert shipper["objectStorageConfig"] == {"name": "thanos-warm-shipper", "key": "objstore.yml"}
    storage = cast("dict[str, object]", shipper["objectStorageConfig"])
    storage["name"] = "thanos-objstore-raw"
    assert shipper["volumeMounts"] == [
        {"mountPath": "/trust", "name": "thanos-warm-ca", "readOnly": True}
    ]
    shipper["volumeMounts"] = [{"mountPath": "/var/lib/socrat-thanos", "name": "thanos-data"}]
    assert reviewed["volumes"][0] == {
        "name": "thanos-warm-ca",
        "secret": {
            "secretName": "thanos-warm-api-tls",
            "items": [{"key": "ca.crt", "path": "ca.crt"}],
        },
    }
    reviewed["volumes"][0] = {
        "name": "thanos-data",
        "hostPath": {"path": "/var/lib/socrat-thanos", "type": "Directory"},
    }
    source = yaml.safe_load((ROOT / "charts/prometheus/values.yaml").read_text())[
        "kube-prometheus-stack"
    ]["prometheus"]["prometheusSpec"]
    assert reviewed["containers"] == source["containers"], (
        "OTel overrides differ from owning inputs"
    )
    collector, probes = reviewed["containers"]
    assert collector["name"] == "otel-cluster"
    assert collector["args"] == [
        "--config=/etc/otel/config/collector.yaml",
        "--config=/etc/otel/software-updates/collector.yaml",
    ]
    assert collector["image"] == OTEL_COLLECTOR_IMAGE
    assert collector["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "runAsGroup": 2000,
        "runAsNonRoot": True,
        "runAsUser": 1000,
    }
    assert collector["ports"] == [
        {
            "containerPort": 4317,
            "hostIP": "10.250.0.1",
            "hostPort": 4317,
            "name": "otel-grpc",
            "protocol": "TCP",
        }
    ]
    assert collector["volumeMounts"] == [
        {"mountPath": "/etc/otel/config", "name": "otel-config", "readOnly": True},
        {"mountPath": "/etc/otel/tls", "name": "otel-tls", "readOnly": True},
        {"mountPath": "/etc/otel/source-auth", "name": "otel-source-auth", "readOnly": True},
        {"mountPath": "/etc/prometheus/certs", "name": "otel-source-tls", "readOnly": True},
        {
            "mountPath": "/var/lib/otel-data",
            "name": "metrics-s5-tsdb",
            "subPath": "prometheus-db",
        },
        {
            "name": "software-update-otel",
            "mountPath": "/etc/otel/software-updates",
            "readOnly": True,
        },
    ], "OTel mount authority changed"
    assert probes == {
        "name": "prometheus",
        **{
            probe: {
                "exec": {
                    "command": ["/bin/promtool", "check", probe_kind, "--url=http://127.0.0.1:9090"]
                }
            }
            for probe, probe_kind in [
                ("livenessProbe", "healthy"),
                ("readinessProbe", "ready"),
                ("startupProbe", "ready"),
            ]
        },
    }
    assert reviewed.pop("podMetadata") == {
        "annotations": {
            "homelab.alchemmist.xyz/software-update-scrape-version": "2",
            "homelab.alchemmist.xyz/otel-config-sha256": SOFTWARE_UPDATE_CONFIG_SHA256,
        }
    }
    reviewed.pop("containers")
    extension: dict[str, object] = {
        "name": "software-update-otel",
        "configMap": {"name": "software-update-otel"},
    }
    assert reviewed["volumes"].count(extension) == 1
    reviewed["volumes"].remove(extension)
    return cast("dict[str, object]", result)


def migration_payload(document: _RenderedDoc) -> dict[str, object]:
    """Check declared runtime overrides before comparing the unchanged handoff payload."""
    kind = document["kind"]
    name = document["metadata"]["name"]
    if (kind, name) == ("PrometheusRule", "kube-prometheus-stack-node-exporter"):
        return _saturation_patch(document)
    if (kind, name) == ("PrometheusRule", "kube-prometheus-stack-kubernetes-apps"):
        return _apps_patch(document)
    if kind not in {"Prometheus", "Alertmanager", "Deployment"} and (kind, name) != (
        "ServiceMonitor",
        "kube-prometheus-stack-apiserver",
    ):
        return cast("dict[str, object]", document)
    result = copy.deepcopy(document)
    spec = result["spec"]
    if kind == "ServiceMonitor":
        _monitor_patch(spec)
    elif kind in {"Alertmanager", "Deployment"}:
        _placement_patch(spec, kind, name)
    else:
        return _shipper_patch(document)
    return cast("dict[str, object]", result)


def test_disjoint_complete_payload_identical_handoff() -> None:
    """Verify the disjoint complete payload produces the identical handoff.

    The reviewed additive rule is pinned without refreshing the
    historical fixture; the pin was refreshed only for the yamllint
    line-length rewrap of the SocratScheduledJobStale expr, which was
    whitespace-only with tokens and semantics unchanged
    (promtool-verified).
    """
    fixture = json.loads((ROOT / "tests/fixtures/prometheus-service-handoff.json").read_text())
    rescue = json.loads((ROOT / "tests/fixtures/metrics-rescue-extension.json").read_text())
    assert set(rescue).isdisjoint(fixture)
    assert JOB_FAILURES_KEY not in rescue
    assert "ConfigMap/cattle-monitoring-system/software-update-otel" not in rescue
    actual = {}
    all_owners = {}
    for name in COMPONENTS:
        for d in render(name):
            k = key(d)
            assert k not in all_owners, "Duplicate owner: " + k
            all_owners[k] = name
            if k == "PrometheusRule/cattle-monitoring-system/kube-prometheus-stack-node-saturation":
                assert name == "node-exporter"
                (group,) = d["spec"]["groups"]
                (rule,) = cast("list[dict[str, object]]", group["rules"])
                assert rule["alert"] == "NodeSystemSaturation"
                assert rule["for"] == "15m"
                special, normal = str(rule["expr"]).split("\nor\n")
                assert 'node="socrat-4"' in special
                assert special.endswith("> 6)")
                assert 'node!="socrat-4"' in normal
                assert normal.endswith("> 2)")
                continue
            if k == "ConfigMap/cattle-monitoring-system/software-update-otel":
                assert name == "prometheus"
                software_update_extension(d)
                continue
            if k in rescue:
                assert name == "prometheus"
                assert (
                    hashlib.sha256(
                        json.dumps(d, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest()
                    == rescue[k]
                )
                continue
            if k == JOB_FAILURES_KEY:
                assert name == "prometheus"
                (group,) = d["spec"]["groups"]
                rules = cast("list[dict[str, object]]", group["rules"])
                assert [r["alert"] for r in rules] == [
                    "KubeJobFailed",
                    "SocratScheduledJobStale",
                    "SocratPrAgentWebhookRedeliveryFailed",
                ]
                payload = json.dumps(d, sort_keys=True, separators=(",", ":")).encode()
                assert (
                    hashlib.sha256(payload).hexdigest()
                    == "d6adb0136f014dc02bd53a841a7c1644022ed4460d25b688b242901982e22769"
                )
                continue
            actual[k] = {
                "owner": name,
                "sha256": hashlib.sha256(
                    json.dumps(migration_payload(d), sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest(),
            }
    assert set(all_owners) == set(fixture) | set(rescue) | {
        "PrometheusRule/cattle-monitoring-system/kube-prometheus-stack-node-saturation",
        "ConfigMap/cattle-monitoring-system/software-update-otel",
        JOB_FAILURES_KEY,
    }
    assert len(actual) == EXPECTED_RESOURCE_COUNT
    assert actual == fixture


def test_each_application_has_only_its_own_runtime() -> None:
    """Test behavior for test_each_application_has_only_its_own_runtime."""
    runtime = {
        "Prometheus": "prometheus",
        "Alertmanager": "alertmanager",
        "DaemonSet": "node-exporter",
    }
    for name in COMPONENTS:
        docs = render(name)
        kinds = {d["kind"] for d in docs}
        for kind, owner in runtime.items():
            assert (kind in kinds) == (name == owner)
        deps = [d for d in docs if d["kind"] == "Deployment"]
        if name == "prometheus":
            assert {d["metadata"]["name"] for d in deps} == {
                "metrics-shadow-v1",
                "metrics-shadow-query-v1",
            }
        else:
            assert len(deps) == int(name in ("prometheus-operator", "kube-state-metrics"))
        assert ("CustomResourceDefinition" in kinds) == (name == "prometheus-operator")
        if name != "prometheus-operator":
            assert not kinds & {"MutatingWebhookConfiguration", "ValidatingWebhookConfiguration"}


def test_offline_source_is_immutable_shared_code_not_shared_ownership() -> None:
    """Test behavior for test_offline_source_is_immutable_shared_code_not_shared_ownership."""
    archive = ROOT / "charts/_vendor/kube-prometheus-stack-92.10.0.tgz"
    expected = (archive.with_suffix(".sha256")).read_text().split()[0]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == expected
    for name in COMPONENTS:
        chart = ROOT / "charts" / name
        dep = yaml.safe_load((chart / "Chart.yaml").read_text())["dependencies"]
        assert dep == [
            {
                "name": "kube-prometheus-stack",
                "version": "92.10.0",
                "repository": "https://prometheus-community.github.io/helm-charts",
            }
        ]
        link = chart / "charts/kube-prometheus-stack-92.10.0.tgz"
        assert link.is_symlink()
        assert link.resolve() == archive.resolve()
        app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())
        assert app["spec"]["project"] == "default"
        assert app["spec"]["source"]["path"] == "charts/" + name
        assert app["spec"]["source"]["helm"] == {
            "releaseName": "kube-prometheus-stack",
            "parameters": [],
            "valueFiles": ["alert-graphs.values.yaml"]
            + (
                ["../../deploy/storage/alertmanager-nfs/cutover.values.yaml"]
                if name == "alertmanager"
                else []
            ),
        }
        assert app["spec"]["syncPolicy"]["automated"] == {"prune": False, "selfHeal": True}


def test_aggregate_application_and_values_are_gone() -> None:
    """Test behavior for test_aggregate_application_and_values_are_gone."""
    assert not (ROOT / "deploy/argocd/apps/prometheus-stack.yaml").exists()
    assert not (ROOT / "deploy/platform/prometheus-stack").exists()


@pytest.mark.parametrize(
    "violation",
    ["scrape-target", "second-owner", "otel-image", "otel-mount", "probe", "retention", "service"],
)
def test_current_extension_projection_rejects_mutations(violation: str) -> None:
    """The historical comparison stays strict after validating each new input."""
    test_disjoint_complete_payload_identical_handoff()
    graphs = {name: copy.deepcopy(render(name)) for name in COMPONENTS}
    docs = graphs["prometheus"]
    config = next(
        d
        for d in docs
        if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "software-update-otel"
    )
    prom = next(d for d in docs if d["kind"] == "Prometheus")
    if violation == "scrape-target":
        config["data"]["collector.yaml"] = config["data"]["collector.yaml"].replace(
            "monitoring-update-watch.cattle-monitoring-system.svc.cluster.local:8080",
            "unreviewed:8080",
        )
    elif violation == "second-owner":
        graphs["alertmanager"].append(copy.deepcopy(config))
    elif violation == "otel-image":
        prom["spec"]["containers"][0]["image"] = "unreviewed:latest"
    elif violation == "otel-mount":
        prom["spec"]["containers"][0]["volumeMounts"][0]["readOnly"] = False
    elif violation == "retention":
        prom["spec"]["retention"] = "12h"
    elif violation == "probe":
        prom["spec"]["containers"][1]["readinessProbe"]["exec"]["command"][-1] = (
            "--url=http://unreviewed:9090"
        )
    else:
        next(d for d in docs if d["kind"] == "Service")["spec"]["type"] = "NodePort"
    with (
        patch(
            "tests.medium.test_prometheus_component_ownership.render",
            side_effect=lambda name: graphs[name],
        ),
        pytest.raises(AssertionError),
    ):
        test_disjoint_complete_payload_identical_handoff()
