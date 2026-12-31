"""Live source expressions, stock exporter isolation, and gray-vs-down contracts."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]

PROBE_RUN_AS_UID = 19091
PUBLIC_IP_TARGET_COUNT = 3
DASH = json.loads((ROOT / "charts/monitoring-k3s/dashboards/traffic-light.json").read_text())


def panel(n: int) -> dict[str, object]:
    return cast("dict[str, object]", next(p for p in DASH["panels"] if p["id"] == n))


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered document value to its mapping."""
    return cast("dict[str, object]", value)


def _mappings(value: object) -> "list[dict[str, object]]":
    """Narrow one rendered document value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


def expr_of(n: int) -> str:
    """Return the first PromQL expression of a numbered traffic-light panel."""
    target = _g(_mappings(panel(n)["targets"])[0])
    return cast("str", target["expr"])


def series(
    name: str,
    value: float,
    labels: str = 'job="node-exporter",node="socrat-4"',
    samples: int = 20,
) -> dict[str, str]:
    return {
        "series": name + "{" + labels + "}",
        "values": str(value) + ("x" + str(samples) if samples else ""),
    }


class DirectIpTest(unittest.TestCase):
    """Tests for DirectIpTest."""

    def test_rendered_probe_and_existing_authenticated_pipeline(self) -> None:
        rendered = subprocess.check_output(
            [
                "helm",
                "template",
                "monitoring-k3s",
                str(ROOT / "charts/monitoring-k3s"),
                "--namespace",
                "cattle-monitoring-system",
            ],
            text=True,
        )
        docs = [d for d in yaml.safe_load_all(rendered) if d]

        def obj(kind: str, name: str) -> dict[str, object]:
            return cast(
                "dict[str, object]",
                next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name),
            )

        deployment = obj("Deployment", "socrat-public-ip-probes")
        pod = _g(_g(_g(deployment["spec"])["template"])["spec"])
        containers = _mappings(pod["containers"])
        assert pod["hostNetwork"]
        assert not pod["automountServiceAccountToken"]
        assert _g(pod["securityContext"])["runAsUser"] == PROBE_RUN_AS_UID
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-0"}
        c = containers[0]
        assert "--web.listen-address=192.168.0.23:19116" in cast("list[str]", c["args"])
        assert _g(c["securityContext"])["capabilities"] == {"drop": ["ALL"]}
        assert not _g(c["securityContext"])["allowPrivilegeEscalation"]
        probes_data = _g(obj("ConfigMap", "socrat-public-ip-probes")["data"])
        cfg = yaml.safe_load(cast("str", probes_data["blackbox.yml"]))
        assert cfg["modules"]["direct_tcp"]["tcp"]["source_ip_address"] == "192.168.0.23"
        assert "http" not in cfg["modules"]["direct_tcp"]
        native_data = _g(obj("ConfigMap", "socrat-tv-native-metrics")["data"])
        native = yaml.safe_load(cast("str", native_data["collector.yaml"]))
        jobs = cast(
            "list[dict[str, object]]", native["receivers"]["prometheus"]["config"]["scrape_configs"]
        )
        direct = [j for j in jobs if cast("str", j["job_name"]).startswith("public-ip-")]
        assert len(direct) == PUBLIC_IP_TARGET_COUNT
        assert {cast("list[str]", _g(j["params"])["target"])[0] for j in direct} == {
            "109.173.40.247:443",
            "109.120.141.60:443",
            "91.189.82.238:443",
        }
        assert all(
            _g(_mappings(j["static_configs"])[0])["targets"] == ["192.168.0.23:19116"]
            for j in direct
        )
        (activity,) = [j for j in jobs if cast("str", j["job_name"]) == "n8n-activity-db"]
        assert activity["static_configs"] == [
            {"targets": ["pg-common-primary-metrics.postgres.svc:9187"]}
        ]
        assert activity["metric_relabel_configs"] == [
            {
                "source_labels": ["__name__"],
                "regex": "cnpg_(n8n_activity_starts|socrat_amqp_grant_expires_seconds)",
                "action": "keep",
            }
        ]
        assert native["exporters"]["otlp"]["tls"]["cert_file"] == "/tls/tls.crt"
        assert {j["job_name"] for j in jobs if j not in direct} == {
            "socrat-n8n-activity",
            "n8n-activity-db",
            "socrat-argocd",
            "socrat-bot-amqp",
            "wishlist",
        }
        (bot,) = [j for j in jobs if j["job_name"] == "socrat-bot-amqp"]
        assert bot["static_configs"] == [
            {"targets": ["socrat-bot.socrat-bot.svc.cluster.local:8080"]}
        ]
        assert bot["metrics_path"] == "/internal/amqp-metrics"
        assert bot["follow_redirects"] is False
        assert _mappings(bot["metric_relabel_configs"])[-1] == {
            "action": "labelkeep",
            "regex": "__name__|channel|instance|job",
        }
        policy = _g(obj("NetworkPolicy", "socrat-n8n-activity")["spec"])
        assert {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "socrat-bot"}
                    },
                    "podSelector": {
                        "matchLabels": {
                            "app.kubernetes.io/name": "socrat-bot",
                            "app.kubernetes.io/instance": "socrat-bot",
                            "app.kubernetes.io/component": "bot",
                        }
                    },
                }
            ],
            "ports": [{"port": 8082, "protocol": "TCP"}],
        } in _mappings(policy["egress"])
        activity = obj("Deployment", "socrat-n8n-activity")
        assert "checksum/native-pipeline" in _g(
            _g(_g(_g(activity["spec"])["template"])["metadata"])["annotations"]
        )

    def test_host4_is_a_real_kubernetes_worker_again(self) -> None:
        e = expr_of(926)
        assert "kube_node_status_condition" in e
        assert 'node="socrat-4"' in e
        assert "timestamp(" in e
        assert "or vector(-2)" in e

    @unittest.skipUnless(shutil.which("promtool"), "promtool required")
    def test_actual_panel_expressions_down_pressure_stale_and_no_vpn_coupling(
        self,
    ) -> None:
        """Verify the actual panel expressions under down, pressure and stale inputs.

        Even firing old VPN/edge alerts cannot override a
        direct green, and a legacy in-cluster probe alone
        cannot falsely supply direct telemetry.
        """
        cases = []

        def add(
            expr: str,
            data: "list[dict[str, str]]",
            value: float,
            when: str = "3m",
        ) -> None:
            cases.append(
                {
                    "interval": "15s",
                    "input_series": data,
                    "promql_expr_test": [
                        {
                            "expr": expr,
                            "eval_time": when,
                            "exp_samples": [{"labels": "{}", "value": value}],
                        }
                    ],
                }
            )

        e = expr_of(926)

        def ready(value: float, samples: int = 20) -> dict[str, str]:
            return series(
                "kube_node_status_condition",
                value,
                'node="socrat-4",condition="Ready",status="true"',
                samples,
            )

        add(e, [ready(1)], 0)
        add(e, [ready(0)], 2)
        add(
            e,
            [
                ready(1),
                series(
                    "kube_node_status_condition",
                    1,
                    'node="socrat-4",condition="MemoryPressure",status="true"',
                ),
            ],
            1,
        )
        add(e, [], -2)
        add(e, [ready(1, 0)], -2)
        for pid, sid in [(905, "edge-home"), (906, "edge-vps"), (928, "edge-moscow")]:
            e = expr_of(pid)
            lab = (
                f'job="public-ip-probes",service_id="{sid}",probe_observer="socrat-0"'
                f',probe_path="direct-home-wan-v2"'
            )
            add(e, [series("up", 1, lab), series("probe_success", 1, lab)], 0)
            add(e, [series("up", 1, lab), series("probe_success", 0, lab)], 2)
            add(e, [series("up", 0, lab), series("probe_success", 1, lab)], -2)
            add(e, [series("up", 1, lab)], -2)
            add(
                e,
                [series("up", 1, lab), series("probe_success", 1, lab, samples=0)],
                -2,
            )
            add(e, [], -2)
            add(
                e,
                [
                    series("up", 1, lab),
                    series("probe_success", 1, lab),
                    series(
                        "ALERTS",
                        1,
                        'alertname="SocratServiceEdgeVpsUnavailable",alertstate="firing",service_id="edge-vps"',
                    ),
                ],
                0,
            )
            add(
                e,
                [series("probe_success", 1, f'job="service-probes",service_id="{sid}"')],
                -2,
            )
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "cases.yml"
            p.write_text(
                yaml.safe_dump({"rule_files": [], "evaluation_interval": "15s", "tests": cases})
            )
            r = subprocess.run(
                ["promtool", "test", "rules", str(p)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert r.returncode == 0, r.stdout + r.stderr

    @unittest.skipUnless(shutil.which("promtool"), "promtool required")
    def test_mode_missing_is_not_off(self) -> None:
        e = expr_of(9)

        def case(data: "list[dict[str, str]]", value: float) -> dict[str, object]:
            return {
                "interval": "15s",
                "input_series": data,
                "promql_expr_test": [
                    {
                        "expr": e,
                        "eval_time": "3m",
                        "exp_samples": [{"labels": "{}", "value": value}],
                    }
                ],
            }

        cases = [
            case([], -2),
            case([series("socrat_vpn_fallback_active", 0, 'job="node-exporter"')], -2),
            case([series("socrat_vpn_fallback_active", 1, 'job="node-exporter"')], -2),
            case(
                [
                    series(
                        "socrat_vpn_fallback_active",
                        0,
                        'job="node-exporter"',
                        samples=0,
                    )
                ],
                -2,
            ),
        ]
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "cases.yml"
            p.write_text(yaml.safe_dump({"rule_files": [], "tests": cases}))
            r = subprocess.run(
                ["promtool", "test", "rules", str(p)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert r.returncode == 0, r.stdout + r.stderr
