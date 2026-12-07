"""Regression contracts for the sidecar health probes of the Grafana release.

k8s-sidecar 2.x always starts a /healthz listener on HEALTH_PORT. Upstream ships
the shared sidecar.livenessProbe / sidecar.readinessProbe hooks empty, so both
long-running watchers ran with no probe at all: a dashboard watch that stalled
silently left Grafana reporting Ready while the cluster drifted away from Git.

The hooks are shared by every enabled watcher and upstream has no per-sidecar
probe hook, so the probe port and each watcher's HEALTH_PORT have to agree by
hand. That is exactly the coupling these tests guard.
"""

import pathlib
import shutil
import unittest
from typing import Any  # noqa: F401  (typing only)

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/grafana"
RELEASE = "kube-prometheus-stack"
NAMESPACE = "grafana"
HEALTH_PATH = "/healthz"
HEALTH_PORT = 8085
WATCHERS = ("grafana-sc-dashboard", "grafana-sc-datasources")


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
        """The shared hook has to dial each watcher's own HEALTH_PORT."""
        for name, container in self.containers().items():
            health = {
                entry["name"]: entry.get("value")
                for entry in container.get("env", [])
                if entry["name"] == "HEALTH_PORT"
            }
            assert health.get("HEALTH_PORT") == str(HEALTH_PORT), (
                f"{name} HEALTH_PORT is {health.get('HEALTH_PORT')!r}, the shared "
                f"probe targets {HEALTH_PORT}"
            )
            for kind in ("readinessProbe", "livenessProbe"):
                assert container[kind]["httpGet"]["port"] == HEALTH_PORT, (
                    f"{name} {kind} probes {container[kind]['httpGet']['port']}, "
                    f"its listener is on {HEALTH_PORT}"
                )

    def test_health_port_does_not_collide_with_the_alert_graphs_gateway(self) -> None:
        """8080 is already this pod's in-pod gateway, which is why 8085 is pinned."""
        containers = self.containers()
        grafana = next(
            container
            for pod in self.pods
            for container in pod["containers"]
            if container["name"] == "grafana"
        )
        used = {
            port["containerPort"]
            for container in [grafana, *containers.values()]
            for port in container.get("ports", [])
        }
        assert HEALTH_PORT not in used, (
            f"{HEALTH_PORT} is already exposed: {sorted(used)}"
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

        assert checksum(str(HEALTH_PORT)) == checksum("8086"), (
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
                <= container["readinessProbe"]["timeoutSeconds"]
            ), f"{name} liveness timeout is looser than readiness"


if __name__ == "__main__":
    unittest.main()
