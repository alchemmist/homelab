"""Regression contract for the monitoring-etcd-metrics proxy probes.

The proxy is a hostNetwork DaemonSet whose nginx binds exactly one address: the
node address its start script selects into METRICS_BIND. A probe has to dial that
address. A port-only tcpSocket probe dials the pod IP instead, which under
hostNetwork is not the bound address and answers connection-refused; the pod then
never turns Ready, so such a probe restarts a perfectly healthy etcd metrics path
on every node, forever. Naming any single host is equally wrong on a DaemonSet,
where each pod binds a different node's address.

So the probe reads $METRICS_BIND from the process already bound to it: the same
source of truth the listener uses. These tests pin that, because all three wrong
variants render as valid YAML and pass kube-linter.
"""

import pathlib
import shutil
import unittest
from typing import ClassVar, cast, override

import yaml

from ci.quality.common import command


def _mapping(value: object) -> dict[str, object]:
    """Certify one rendered mapping without certifying its runtime fields."""
    return cast("dict[str, object]", value)


def _strings(value: object) -> list[str]:
    """Certify one rendered string list."""
    return cast("list[str]", value)


def _probe_script(container: dict[str, object], kind: str) -> str:
    """Join one probe's exec command line back into one script string."""
    return " ".join(
        _strings(_mapping(_mapping(container[kind]).get("exec", {})).get("command", []))
    )


ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/monitoring-k3s"
RELEASE = "monitoring-etcd-metrics"
NAMESPACE = "monitoring-k3s"
DAEMONSET = "monitoring-etcd-metrics"
PROBES = ("readinessProbe", "livenessProbe")


def _values() -> dict[str, object]:
    """Read the chart's own defaults, which are the render's only input."""
    with (ROOT / CHART / "values.yaml").open(encoding="utf-8") as handle:
        return cast("dict[str, object]", yaml.safe_load(handle))


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class EtcdMetricsProxyProbeTests(unittest.TestCase):
    """The probe must dial the address the proxy actually binds."""

    daemonsets: ClassVar[list[dict[str, object]]]
    configmaps: ClassVar[list[dict[str, object]]]
    values: ClassVar[dict[str, object]]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        """Render the chart once and keep the DaemonSet plus its ConfigMap."""
        helm = shutil.which("helm")
        assert helm is not None
        result = command(
            [helm, "template", RELEASE, CHART, "--namespace", NAMESPACE],
            timeout=180,
        )
        documents = [
            document for document in yaml.safe_load_all(result.stdout) if isinstance(document, dict)
        ]
        cls.daemonsets = [
            cast("dict[str, object]", document)
            for document in documents
            if document.get("kind") == "DaemonSet" and document["metadata"]["name"] == DAEMONSET
        ]
        cls.configmaps = [
            cast("dict[str, object]", document)
            for document in documents
            if document.get("kind") == "ConfigMap"
            and document["metadata"]["name"] == f"{DAEMONSET}-config"
        ]
        cls.values = _values()

    def container(self) -> dict[str, object]:
        """Return the single nginx proxy container."""
        assert len(self.daemonsets) == 1, "expected exactly one proxy DaemonSet"
        daemonset = self.daemonsets[0]
        spec = _mapping(_mapping(_mapping(daemonset["spec"])["template"])["spec"])
        assert spec.get("hostNetwork") is True, "probe reasoning assumes hostNetwork"
        containers = cast("list[dict[str, object]]", spec["containers"])
        assert len(containers) == 1, "expected exactly one proxy container"
        return containers[0]

    def nginx_bind(self) -> str:
        """Return the address the listener binds, straight out of the rendered config."""
        assert len(self.configmaps) == 1, "expected exactly one proxy ConfigMap"
        configmap = self.configmaps[0]
        data = cast("dict[str, str]", configmap["data"])
        template = data["nginx.conf.template"]
        return next(line for line in template.splitlines() if line.strip().startswith("listen"))

    def test_both_probes_exist(self) -> None:
        """An unprobed proxy can sit Scheduled and permanently unscraped."""
        container = self.container()
        for kind in PROBES:
            assert container.get(kind), f"proxy lost its {kind}"

    def test_probes_are_not_bare_port_tcpsocket(self) -> None:
        """A bare port probe dials the pod IP, which this listener never binds.

        This is the regression that motivated the exec probe: it renders fine and
        passes kube-linter while failing every kubelet poll in production.
        """
        container = self.container()
        for kind in PROBES:
            probe = _mapping(container[kind])
            socket = probe.get("tcpSocket")
            assert socket is None or "host" in _mapping(socket), (
                f"{kind} is a port-only tcpSocket probe; under hostNetwork it dials "
                "the pod IP instead of $METRICS_BIND and never passes"
            )

    def test_probes_resolve_the_host_from_the_binding(self) -> None:
        """The host must come from METRICS_BIND, not from a hard-coded address."""
        container = self.container()
        for kind in PROBES:
            probe = _mapping(container[kind])
            command = _mapping(probe.get("exec", {})).get("command")
            assert command, f"{kind} is not an exec probe"
            script = " ".join(_strings(command))
            assert "METRICS_BIND" in script, (
                f"{kind} does not read $METRICS_BIND, so its host can drift from "
                "the address nginx binds"
            )

    def test_probe_host_is_not_hard_coded_to_one_node(self) -> None:
        """Each pod binds a different node's address, so no literal host is valid."""
        container = self.container()
        nodes = cast("dict[str, str]", self.values["nodes"])
        assert len(nodes) > 1, "test assumes a multi-node binding map"
        for kind in PROBES:
            script = _probe_script(container, kind)
            for address in nodes.values():
                assert address not in script, (
                    f"{kind} hard-codes {address}, which only exists on one node"
                )

    def test_probe_port_follows_the_scrape_port(self) -> None:
        """One port value feeds both the Endpoints and the probe."""
        port = self.values["port"]
        container = self.container()
        for kind in PROBES:
            script = _probe_script(container, kind)
            assert str(port) in script, f"{kind} does not probe the metrics port {port}"

    def test_probe_only_opens_a_connection(self) -> None:
        """Never speak HTTP: /metrics needs the bearer token and 403s without it.

        A probe that speaks would also add a kubelet-paced proxy hop to etcd
        beside the 5s scrape.
        """
        container = self.container()
        for kind in PROBES:
            probe = _mapping(container[kind])
            assert "httpGet" not in probe, f"{kind} speaks HTTP and would read 403"
            script = _probe_script(container, kind)
            assert "nc -z" in script, f"{kind} does not use a connect-only check"

    def test_listener_binds_the_variable_the_probe_reads(self) -> None:
        """Probe host and listener host have to share one source of truth."""
        line = self.nginx_bind()
        assert "${METRICS_BIND}" in line, (
            f"listener no longer binds $METRICS_BIND ({line.strip()!r}), so the "
            "probe host and the bound address can drift apart"
        )

    def test_start_script_still_selects_the_bind_address(self) -> None:
        """The case statement is what makes $METRICS_BIND node-correct.

        Asserts against the live render's own `args`, not a `yaml.dump` round-trip
        of the whole container (which is true for any container that merely
        mentions the name somewhere), and pairs the existence check with a probe
        wiring check so the test is not satisfiable by a correct-looking case
        block whose value never reaches the probe.
        """
        script = "\n".join(_strings(self.container()["args"]))
        assert "METRICS_BIND=" in script, "the start script no longer assigns METRICS_BIND per node"
        probe_reads_bind = any(
            "METRICS_BIND" in _probe_script(self.container(), kind) for kind in PROBES
        )
        assert probe_reads_bind, (
            "the start script assigns METRICS_BIND but no probe reads it, so a "
            "correct case block still cannot keep probe and listener in sync"
        )

    def test_probe_uses_address_recorded_by_listener(self) -> None:
        container = self.container()
        args = _strings(container["args"])
        assert "mv /tmp/metrics-bind.next /tmp/metrics-bind" in args[0]
        assert '"$METRICS_BIND" > /tmp/metrics-bind.next' in args[0]
        for kind in PROBES:
            command = _strings(_mapping(_mapping(container[kind])["exec"])["command"])
            assert "METRICS_BIND=$(cat /tmp/metrics-bind)" in command[-1]

    def test_config_checksum_annotation_present(self) -> None:
        """The listener config is baked in, so a config edit must roll the pods."""
        daemonset = self.daemonsets[0]
        template = _mapping(_mapping(daemonset["spec"])["template"])
        annotations = _mapping(_mapping(template["metadata"])["annotations"])
        assert any(key.endswith("checksum/config") for key in annotations), (
            "proxy pods no longer roll when the nginx config changes"
        )

    def test_script_case_map_matches_the_nodes_values_map(self) -> None:
        """Require the listener map to agree with the inventory."""
        script = "\n".join(_strings(self.container()["args"]))
        import re

        case_lines = re.findall(r"^\s*(\S+)\)\s*METRICS_BIND=(\S+)\s*;;\s*$", script, re.MULTILINE)
        assert case_lines, "no per-node METRICS_BIND case lines found in the script"
        script_map = dict(case_lines)
        nodes = cast("dict[str, str]", self.values["nodes"])
        assert script_map == nodes, (
            f"start-script case map {script_map} does not match .Values.nodes "
            f"{self.values['nodes']}; the probe would dial an address nginx "
            "did not bind"
        )


if __name__ == "__main__":
    unittest.main()
