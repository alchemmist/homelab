"""Regression contracts for the sidecar health probes of the Grafana release.

k8s-sidecar 2.x always starts a /healthz listener on HEALTH_PORT. Upstream ships
the shared sidecar.livenessProbe / sidecar.readinessProbe hooks empty, so both
long-running watchers ran with no probe at all: a dashboard watch that stalled
silently left Grafana reporting Ready while the cluster drifted away from Git.

The two watchers share one Pod network namespace, and the k8s-sidecar health
server is a stdlib ThreadingHTTPServer with no SO_REUSEPORT (verified in
quay.io/kiwigrid/k8s-sidecar:2.14.1 healthz.py), so a single shared port for
both listeners would collide on the second bind (EADDRINUSE) and silently lose
that watcher's /healthz listener. Upstream has no per-sidecar probe hook, so
the chart's vendored _pod.tpl adds one (falls back to the shared hook), and
each watcher pins its own HEALTH_PORT: dashboards 8084, datasources 8082. That
is exactly the coupling these tests guard.
"""

import pathlib
import shutil
import unittest
from typing import Any

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/grafana"
RELEASE = "kube-prometheus-stack"
NAMESPACE = "grafana"
HEALTH_PATH = "/healthz"
# Each watcher owns its own listener in the shared Pod network namespace.
# Distinct ports; the sidecar health server does not set SO_REUSEPORT.
WATCHER_HEALTH_PORT = {
    "grafana-sc-dashboard": 8084,
    "grafana-sc-datasources": 8082,
}
WATCHERS = tuple(WATCHER_HEALTH_PORT)


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class GrafanaSidecarProbeTests(unittest.TestCase):
    """The enabled watchers must be probed, and probed on their own listener."""

    @classmethod
    def setUpClass(cls) -> None:
        """Render the release once; every assertion reads the same documents."""
        helm = shutil.which("helm")
        assert helm is not None
        result = command(
            [
                helm,
                "template",
                RELEASE,
                CHART,
                "--namespace",
                NAMESPACE,
                "--values",
                str(ROOT / "charts" / "grafana" / "values.yaml"),
            ],
            timeout=180,
        )
        cls.documents = [
            document
            for document in yaml.safe_load_all(result.stdout)
            if isinstance(document, dict)
        ]
        cls.pods = [
            document["spec"]["template"]["spec"]
            for document in cls.documents
            if document.get("kind") == "Deployment"
            and document["metadata"]["name"] == f"{RELEASE}-grafana"
        ]

    def containers(self) -> dict[str, dict[str, Any]]:
        """Map container name to spec for the enabled watchers."""
        assert len(self.pods) == 1, "expected exactly one grafana pod template"
        containers = {
            container["name"]: container for container in self.pods[0]["containers"]
        }
        return {name: containers[name] for name in WATCHERS if name in containers}

    def test_both_watchers_are_rendered(self) -> None:
        """Guard the names, so a renamed watcher cannot silently drop the probe."""
        assert sorted(self.containers()) == sorted(WATCHERS)

    def test_each_watcher_has_both_probes(self) -> None:
        """Neither watcher may ship unprobed again."""
        for name, container in self.containers().items():
            assert container.get("readinessProbe"), f"{name} lost its readiness probe"
            assert container.get("livenessProbe"), f"{name} lost its liveness probe"

    def test_probes_target_the_sidecar_health_endpoint(self) -> None:
        """Probe the endpoint k8s-sidecar 2.x actually serves, not a guessed path."""
        for name, container in self.containers().items():
            for kind in ("readinessProbe", "livenessProbe"):
                probe = container[kind]
                assert list(probe) and "httpGet" in probe, (
                    f"{name} {kind} is not an httpGet"
                )
                assert probe["httpGet"]["path"] == HEALTH_PATH, f"{name} {kind} path"

    def test_probe_port_matches_the_listeners_own_health_port(self) -> None:
        """Each watcher's probe has to dial its own HEALTH_PORT, not a sibling's."""
        for name, container in self.containers().items():
            health = {
                entry["name"]: entry.get("value")
                for entry in container.get("env", [])
                if entry["name"] == "HEALTH_PORT"
            }
            want = WATCHER_HEALTH_PORT[name]
            assert health.get("HEALTH_PORT") == str(want), (
                f"{name} HEALTH_PORT is {health.get('HEALTH_PORT')!r}, want {want}"
            )
            for kind in ("readinessProbe", "livenessProbe"):
                assert container[kind]["httpGet"]["port"] == want, (
                    f"{name} {kind} probes {container[kind]['httpGet']['port']}, "
                    f"its listener is on {want}"
                )

    def test_watchers_do_not_share_a_health_listener(self) -> None:
        """One Pod network namespace; a shared port collides on the second bind.

        k8s-sidecar 2.x runs a stdlib ThreadingHTTPServer (no SO_REUSEPORT), so
        two watchers bound to one port would race and the loser would silently
        lose its /healthz listener. Each watcher therefore pins its own port.
        """
        for name, container in self.containers().items():
            assert container["name"] == name
        ports = [
            container["readinessProbe"]["httpGet"]["port"]
            for container in self.containers().values()
        ]
        assert len(set(ports)) == len(ports), (
            f"watchers share a readiness listener port: {ports}"
        )

    def test_health_port_does_not_collide_with_the_grafana_container(self) -> None:
        """Each watcher's own listener must not collide with the grafana container.

        Upstream now renders a containerPort block for both watchers, so kube-linter
        no longer flags them as unprobed. The remaining risk is a watcher that
        reuses a grafana container port (3000, 6060, 9094) as its HEALTH_PORT.
        """
        grafana = next(
            container
            for pod in self.pods
            for container in pod["containers"]
            if container["name"] == "grafana"
        )
        grafana_ports = {port["containerPort"] for port in grafana.get("ports", [])}
        for port in WATCHER_HEALTH_PORT.values():
            assert port not in grafana_ports, (
                f"{port} is already used by the grafana container: {sorted(grafana_ports)}"
            )

    def test_sidecar_values_are_outside_the_config_checksum(self) -> None:
        """Record how this change reaches the pods, so nobody has to re-derive it.

        Upstream's checksum/config covers the Grafana.ini data only, so neither
        HEALTH_PORT nor the probe hooks change the pod template hash: a
        values-only edit here renders the right manifest but does not roll the
        workload. That is accepted (rolling Grafana is the more expensive choice)
        and is why the probes land with a chart bump or a restart. If upstream
        ever starts hashing the sidecar values this test fails, and the comment
        in charts/grafana/values.yaml has to be updated rather than left lying.
        """
        helm = shutil.which("helm")
        assert helm is not None

        def checksum(port: str) -> str:
            result = command(
                [
                    helm,
                    "template",
                    RELEASE,
                    CHART,
                    "--namespace",
                    NAMESPACE,
                    "--values",
                    str(ROOT / "charts" / "grafana" / "values.yaml"),
                    "--set",
                    f"grafana.sidecar.dashboards.env.HEALTH_PORT={port}",
                ],
                timeout=180,
            )
            for document in yaml.safe_load_all(result.stdout):
                if (
                    isinstance(document, dict)
                    and document.get("kind") == "Deployment"
                    and document["metadata"]["name"] == f"{RELEASE}-grafana"
                ):
                    annotations = document["spec"]["template"]["metadata"][
                        "annotations"
                    ]
                    return str(annotations.get("checksum/config"))
            self.fail("grafana deployment not rendered")

        assert checksum(str(WATCHER_HEALTH_PORT["grafana-sc-dashboard"])) == checksum(
            "8086"
        ), (
            "checksum/config now follows the sidecar HEALTH_PORT: this change would "
            "roll on its own, so update the comment in charts/grafana/values.yaml"
        )

    def test_liveness_is_not_tighter_than_readiness(self) -> None:
        """A liveness period below readiness would restart on a transient stall."""
        for name, container in self.containers().items():
            assert (
                container["livenessProbe"]["periodSeconds"]
                >= container["readinessProbe"]["periodSeconds"]
            ), f"{name} liveness polls faster than readiness"
            assert (
                container["livenessProbe"]["timeoutSeconds"]
                >= container["readinessProbe"]["timeoutSeconds"]
            ), f"{name} liveness timeout is tighter than readiness"


if __name__ == "__main__":
    unittest.main()
