"""Tests for VPN composite mode configuration."""

import json
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
TRAFFIC_PANEL_ID = 9
P = next(
    p
    for p in json.loads((ROOT / "charts/monitoring-k3s/dashboards/traffic-light.json").read_text())[
        "panels"
    ]
    if p["id"] == TRAFFIC_PANEL_ID
)


RELAY_IP = "10.250.0.40"
BACKEND_IP = "10.250.0.2"


@dataclass(frozen=True)
class Signals:
    """Per-component promtool input controls."""

    runtime: int = 0
    check: int = 1
    off: int = 0
    success: int = 1
    observed: str = "0+15x20"
    extra: str = ""


DEFAULT_SIGNALS = Signals()


def component(c: str, signals: Signals = DEFAULT_SIGNALS) -> list[dict[str, object]]:
    """Build one component's promtool input series."""
    ip = RELAY_IP if c == "relay" else BACKEND_IP
    labels = f'job="node-exporter",instance="{ip}:9100",component="{c}"' + signals.extra
    data = {
        "runtime": str(signals.runtime) + "x20",
        "check_success": str(signals.check) + "x20",
        "off": str(signals.off) + "x20",
        "observation_success": str(signals.success) + "x20",
        "observed_timestamp_seconds": signals.observed,
    }
    return [
        {"series": "socrat_vpn_component_" + name + "{" + labels + "}", "values": value}
        for name, value in data.items()
    ]


class CompositeModeTest(unittest.TestCase):
    """Tests for CompositeModeTest."""

    def test_contract_and_geometry(self) -> None:
        assert P["gridPos"] == {"x": 4, "y": 0, "w": 2, "h": 2}
        mapping = P["fieldConfig"]["defaults"]["mappings"][0]["options"]
        assert mapping["-2"]["text"] == "NO DATA"
        assert mapping["3"]["text"] == "K3S"
        assert mapping["3"]["color"] == mapping["1"]["color"]
        assert "socrat_vpn_fallback_active" not in P["targets"][0]["expr"]
        assert "component=" in P["targets"][0]["expr"]
        assert "/explore?" in P["fieldConfig"]["defaults"]["links"][0]["url"]

    @unittest.skipUnless(shutil.which("promtool"), "promtool required")
    def test_actual_mode_expression_two_components_partial_total_stale_and_errors(self) -> None:
        cases = []

        def add(name: str, data: list[dict[str, object]], value: float) -> None:
            cases.append(
                {
                    "name": name,
                    "interval": "15s",
                    "input_series": data,
                    "promql_expr_test": [
                        {
                            "expr": P["targets"][0]["expr"],
                            "eval_time": "3m",
                            "exp_samples": [{"labels": "{}", "value": value}],
                        }
                    ],
                }
            )

        add("both Kubernetes", component("relay") + component("backend"), 0)
        add("relay native", component("relay", Signals(runtime=1)) + component("backend"), 1)
        add("backend native", component("relay") + component("backend", Signals(runtime=1)), 1)
        add(
            "both native",
            component("relay", Signals(runtime=1)) + component("backend", Signals(runtime=1)),
            1,
        )
        add(
            "Kube partial failure is amber not total OFF",
            component("relay", Signals(check=0)) + component("backend"),
            3,
        )
        add(
            "native partial failure stays OS amber",
            component("relay", Signals(runtime=1, check=0)) + component("backend"),
            1,
        )
        add(
            "relay has no data sockets",
            component("relay", Signals(runtime=-1, check=0, off=1)) + component("backend"),
            2,
        )
        add(
            "backend has no data sockets",
            component("relay") + component("backend", Signals(runtime=-1, check=0, off=1)),
            2,
        )
        add(
            "one positively dead component is sufficient",
            component("backend", Signals(runtime=-1, check=0, off=1)),
            2,
        )
        add("no observation", [], -2)
        add("missing relay", component("backend"), -2)
        add("missing backend", component("relay"), -2)
        add("observer error", component("relay", Signals(success=0)) + component("backend"), -2)
        add(
            "runtime conflict not green",
            component("relay", Signals(runtime=-1)) + component("backend"),
            -2,
        )
        add(
            "unknown backend runtime",
            component("relay") + component("backend", Signals(runtime=-1)),
            -2,
        )
        add(
            "fresh scrape cannot hide stale file",
            component("relay", Signals(observed="0x20")) + component("backend"),
            -2,
        )
        add(
            "stale OFF is not evidence",
            component("relay", Signals(off=1, observed="0x20")) + component("backend"),
            -2,
        )
        add(
            "future observation is unknown",
            component("relay", Signals(observed="300x20")) + component("backend"),
            -2,
        )
        add(
            "unrelated exporter cannot supply component",
            component("relay")
            + [
                {
                    **s,
                    "series": cast("str", s["series"]).replace(
                        BACKEND_IP + ":9100", "10.250.0.99:9100"
                    ),
                }
                for s in component("backend")
            ],
            -2,
        )
        add(
            "old stale HA labels cannot override fresh healthy",
            component("relay", Signals(extra=',pod="new"'))
            + component(
                "relay",
                Signals(runtime=1, off=1, observed="0x20", extra=',pod="old"'),
            )
            + component("backend"),
            0,
        )
        # Per-file check missing must not be silently treated as successful.
        add(
            "missing check metric",
            [s for s in component("relay") if "check_success" not in cast("str", s["series"])]
            + component("backend"),
            -2,
        )
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "test.json"
            p.write_text(
                json.dumps({"rule_files": [], "evaluation_interval": "15s", "tests": cases})
            )
            r = subprocess.run(
                ["promtool", "test", "rules", str(p)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert r.returncode == 0, r.stdout + r.stderr
