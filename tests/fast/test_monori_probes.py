"""Regression contract for the monori workload probes.

Upstream deploy/docker-compose.yml health-checks both `back` and `sync`, but that
was never ported to Kubernetes: the chart carried only a TCP readiness probe, and
only inside the postgresEnabled branch, so the SQLite path shipped with no probe
at all and a back pod that stopped answering kept serving traffic as Ready.

Each probe has to match what the image really serves. `sync` exposes /health,
`back` exposes /openapi.json (never /api/snapshot, which queries the finance
database on every kubelet poll), and `front` exposes neither, so it gets a TCP
probe rather than an HTTP probe that would fail. These values live in
charts/monori/values.yaml, so the tests read them back out of the render instead
of repeating them.
"""

import pathlib
import shutil
import unittest
from typing import Any

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/monori"
RELEASE = "monori"
NAMESPACE = "monori"
WORKLOADS = {
    "monori-sync": "sync",
    "monori-back": "back",
    "monori": "front",
}
PROBES = ("readinessProbe", "livenessProbe")
# Service name, owning Deployment name, owning container name; they are not
# uniform, so the mapping is spelled out instead of derived.
SERVICE_OWNERS = (
    ("monori-sync", "monori-sync", "sync"),
    ("back", "monori-back", "back"),
    ("monori", "monori", "front"),
)


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class MonoriProbeTests(unittest.TestCase):
    """Every monori workload is probed, on a route its image really serves."""

    @classmethod
    def setUpClass(cls) -> None:
        """Render both deployment modes; the probe set must not depend on either."""
        helm = shutil.which("helm")
        assert helm is not None
        cls.rendered: dict[str, dict[str, dict[str, Any]]] = {}
        cls.values: dict[str, Any] = {}
        with (ROOT / CHART / "values.yaml").open(encoding="utf-8") as handle:
            cls.values = yaml.safe_load(handle)
        for mode, overrides in (
            ("postgres", ["--set", "postgresEnabled=true"]),
            ("sqlite", ["--set", "postgresEnabled=false"]),
        ):
            result = command(
                [
                    helm,
                    "template",
                    RELEASE,
                    CHART,
                    "--namespace",
                    NAMESPACE,
                    *overrides,
                ],
                timeout=180,
            )
            containers: dict[str, dict[str, Any]] = {}
            for document in yaml.safe_load_all(result.stdout):
                if not isinstance(document, dict):
                    continue
                if document.get("kind") != "Deployment":
                    continue
                name = document["metadata"]["name"]
                if name not in WORKLOADS:
                    continue
                for container in document["spec"]["template"]["spec"]["containers"]:
                    containers[container["name"]] = container
            cls.rendered[mode] = containers

    def test_all_three_workloads_render(self) -> None:
        """Guard the names, so a renamed container drops out of the contract."""
        for mode, containers in self.rendered.items():
            assert sorted(containers) == sorted(WORKLOADS.values()), mode

    def test_every_workload_has_both_probes_in_both_modes(self) -> None:
        """The SQLite path used to ship unprobed; neither mode may regress."""
        for mode, containers in self.rendered.items():
            for name, container in containers.items():
                for kind in PROBES:
                    assert container.get(kind), f"{mode}/{name} has no {kind}"

    def test_probe_ports_match_the_listening_ports(self) -> None:
        """A probe aimed at a port the container does not listen on never passes."""
        for mode, containers in self.rendered.items():
            for name, container in containers.items():
                ports = {
                    port.get("containerPort") for port in container.get("ports", [])
                }
                for kind in PROBES:
                    target = self.probe_port(container[kind])
                    assert target in ports, (
                        f"{mode}/{name} {kind} probes {target}, listens on {ports}"
                    )

    @staticmethod
    def probe_port(probe: dict[str, Any]) -> Any:
        """Read the port a probe targets, for either probe style."""
        for handler in ("httpGet", "tcpSocket"):
            if handler in probe:
                return probe[handler]["port"]
        return None

    def test_health_routes_come_from_values(self) -> None:
        """Keep the routes configurable without silently changing what is probed."""
        expected = {
            "sync": self.values["syncHealthPath"],
            "back": self.values["backHealthPath"],
        }
        for mode, containers in self.rendered.items():
            for name, path in expected.items():
                for kind in PROBES:
                    probe = containers[name][kind]
                    assert "httpGet" in probe, f"{mode}/{name} {kind} is not HTTP"
                    assert probe["httpGet"]["path"] == path, (
                        f"{mode}/{name} {kind} probes {probe['httpGet']['path']!r}, "
                        f"values say {path!r}"
                    )

    def test_backend_is_not_probed_through_a_database_route(self) -> None:
        """/api/snapshot queries the finance DB; the kubelet must not call it."""
        for mode, containers in self.rendered.items():
            for kind in PROBES:
                path = containers["back"][kind]["httpGet"]["path"]
                assert not path.startswith("/api/"), (
                    f"{mode}/back {kind} probes {path}, which hits the database"
                )

    def test_front_uses_tcp_because_it_has_no_health_route(self) -> None:
        """front answers GET / from a catch-all SPA fallback, so HTTP lies there."""
        for mode, containers in self.rendered.items():
            for kind in PROBES:
                probe = containers["front"][kind]
                assert "tcpSocket" in probe, (
                    f"{mode}/front {kind} became an HTTP probe; the front image "
                    "serves no health route and the SPA fallback would mask a "
                    "broken bundle"
                )

    def test_sync_probes_the_route_upstream_checks(self) -> None:
        """Pin the parity with deploy/docker-compose.yml sync.healthcheck.test."""
        assert self.values["syncHealthPath"] == "/health"
        assert self.values["backHealthPath"] == "/openapi.json"

    def test_liveness_is_not_tighter_than_readiness(self) -> None:
        """Faster liveness than readiness restarts on a transient stall."""
        for mode, containers in self.rendered.items():
            for name, container in containers.items():
                assert (
                    container["livenessProbe"]["periodSeconds"]
                    >= container["readinessProbe"]["periodSeconds"]
                ), f"{mode}/{name} liveness polls faster than readiness"

    def test_service_targets_still_resolve(self) -> None:
        """Each Service must still select its workload and resolve its port name.

        The Services target the `http` port name, which only resolves against a
        named containerPort, so renaming the port or the pod label breaks routing
        while every probe keeps passing.
        """
        helm = shutil.which("helm")
        assert helm is not None
        result = command(
            [helm, "template", RELEASE, CHART, "--namespace", NAMESPACE], timeout=180
        )
        documents = [
            document
            for document in yaml.safe_load_all(result.stdout)
            if isinstance(document, dict)
        ]
        by_kind: dict[str, dict[str, Any]] = {
            "Service": {},
            "Deployment": {},
        }
        for document in documents:
            if document["kind"] in by_kind:
                by_kind[document["kind"]][document["metadata"]["name"]] = document
        for service_name, deployment_name, container_name in SERVICE_OWNERS:
            service = by_kind["Service"][service_name]
            deployment = by_kind["Deployment"][deployment_name]
            container = deployment["spec"]["template"]["spec"]["containers"][0]
            assert container["name"] == container_name, deployment_name
            selector = service["spec"]["selector"]
            labels = deployment["spec"]["template"]["metadata"]["labels"]
            assert selector.items() <= labels.items(), (
                f"{service_name} selects {selector}, pod labels are {labels}"
            )
            named = {
                port_entry["name"]
                for port_entry in container.get("ports", [])
                if "name" in port_entry
            }
            for port in service["spec"]["ports"]:
                assert port["targetPort"] in named, (
                    f"{service_name} targets {port['targetPort']!r}, container "
                    f"{container_name} names {sorted(named)}"
                )


if __name__ == "__main__":
    unittest.main()
