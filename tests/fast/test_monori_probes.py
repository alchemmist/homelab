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

`SERVICE_OWNERS` below spells out (service name, owning Deployment name, owning
container name) explicitly rather than deriving it: the three are not uniformly
named. `test_probe_ports_match_the_listening_ports` checks every workload's
numeric or named probe target resolves, except front's own numeric value, which
`test_front_probe_targets_a_resolvable_port_key` pins separately since front
probes by port name, not number.
"""

import pathlib
import shutil
import unittest
from typing import ClassVar, cast, override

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

SERVICE_OWNERS = (
    ("monori-sync", "monori-sync", "sync"),
    ("back", "monori-back", "back"),
    ("monori", "monori", "front"),
)


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered manifest node to a mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one rendered manifest node to a list."""
    return cast("list[object]", value)


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class MonoriProbeTests(unittest.TestCase):
    """Every monori workload is probed, on a route its image really serves."""

    rendered: ClassVar["dict[str, dict[str, dict[str, object]]]"]
    mode_args: ClassVar["dict[str, list[str]]"]
    values: ClassVar["dict[str, object]"]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        """Render both deployment modes; the probe set must not depend on either."""
        helm = shutil.which("helm")
        assert helm is not None
        cls.rendered = {}
        cls.mode_args = {}
        with (ROOT / CHART / "values.yaml").open(encoding="utf-8") as handle:
            cls.values = _g(yaml.safe_load(handle))
        for mode, overrides in (
            ("postgres", ["--set", "postgresEnabled=true"]),
            ("sqlite", ["--set", "postgresEnabled=false"]),
        ):
            cls.mode_args[mode] = overrides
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
            containers: dict[str, dict[str, object]] = {}
            for document in yaml.safe_load_all(result.stdout):
                if not isinstance(document, dict):
                    continue
                if document.get("kind") != "Deployment":
                    continue
                name = _g(document["metadata"])["name"]
                if name not in WORKLOADS:
                    continue
                spec = _g(document["spec"])
                pod = _g(_g(spec["template"])["spec"])
                for container in _l(pod["containers"]):
                    node = _g(container)
                    containers[str(node["name"])] = node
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
        """A probe aimed at a port the container does not listen on never passes.

        A probe may target either a numeric containerPort or a named port declared
        in the same container's `ports` list (Kubernetes resolves the name to the
        container's listener); both forms are accepted, anything else is a
        mismatch. Beyond that: every workload here declares exactly one port, and
        the Services route to it by the `http` name (front) or by the same
        numeric value the probes use (back/sync), so the probe and the Service
        must also agree with each other, not merely both resolve.

        The back/sync comparison must not read the values file, the rendered
        container's own `ports` entry, or anything else derived from the same
        knob the probe itself reads -- a change to that knob moves the image
        listener, the containerPort, the probe and the Service together, and a
        same-source comparison stays green no matter what the real number is.
        The value below is checked against the pinned image's own listener
        (back's uvicorn `--port 8000`, sync's nginx `listen 8010`, verified by
        reading those images directly), so it only matches as long as the chart
        is not moved off the port the image actually binds.
        """
        image_bound_port = {"front": 8000, "back": 8000, "sync": 8010}
        for mode, containers in self.rendered.items():
            for name, container in containers.items():
                port_entries = _l(container.get("ports") or [])
                numbers = {cast("int", _g(entry).get("containerPort")) for entry in port_entries}
                names = {str(_g(entry)["name"]) for entry in port_entries if _g(entry).get("name")}
                for kind in PROBES:
                    target = self.probe_port(_g(container[kind]))
                    ok = target in numbers or (isinstance(target, str) and target in names)
                    assert ok, (
                        f"{mode}/{name} {kind} probes {target!r}, "
                        f"listens on ports={sorted(numbers)} names={sorted(names)}"
                    )
                    if name == "front":
                        assert isinstance(target, str), (
                            f"{mode}/front {kind} targets {target!r} numerically, "
                            "but the front Service routes by port name"
                        )
                        assert target in names, (
                            f"{mode}/front {kind} targets {target!r}, "
                            f"not declared as a port name in {sorted(names)}"
                        )
                        declared_number = next(
                            _g(entry).get("containerPort")
                            for entry in port_entries
                            if _g(entry).get("name") == target
                        )
                        assert declared_number == image_bound_port[name], (
                            f"{mode}/front {kind} resolves {target!r} to "
                            f"{declared_number!r}, but the front image listens on "
                            f"{image_bound_port[name]}"
                        )
                    else:
                        assert target == image_bound_port[name], (
                            f"{mode}/{name} {kind} probes {target!r} but the "
                            f"{name} image binds {image_bound_port[name]}"
                        )

    @staticmethod
    def probe_port(probe: "dict[str, object]") -> "int | str | None":
        """Read the port a probe targets, for either probe style."""
        for handler in ("httpGet", "tcpSocket"):
            if handler in probe:
                port = _g(probe[handler])["port"]
                assert isinstance(port, (int, str))
                return port
        return None

    def test_health_routes_come_from_values(self) -> None:
        """Keep the routes configurable without silently changing what is probed.

        An empty or whitespace-only path renders as a self-consistent probe that
        always hits the same endpoint regardless of intent, so the values must
        also be non-empty, not merely equal to themselves.
        """
        expected = {
            "sync": cast("str", self.values["syncHealthPath"]),
            "back": cast("str", self.values["backHealthPath"]),
        }
        for name, path in expected.items():
            assert path, f"{name}HealthPath is empty"
            assert path.strip(), f"{name}HealthPath is whitespace-only"
        for mode, containers in self.rendered.items():
            for name, path in expected.items():
                for kind in PROBES:
                    probe = _g(containers[name][kind])
                    assert "httpGet" in probe, f"{mode}/{name} {kind} is not HTTP"
                    handler = _g(probe["httpGet"])
                    assert handler["path"] == path, (
                        f"{mode}/{name} {kind} probes {handler['path']!r}, values say {path!r}"
                    )

    def test_backend_is_not_probed_through_a_database_route(self) -> None:
        """Prove the /openapi.json probe is really safe as liveness, not just named.

        /api/snapshot runs a real finance-database query, so the kubelet must
        never poll it. The chart probes /openapi.json instead, which FastAPI
        generates from static route/type metadata -- but "FastAPI should treat
        this as static" is a claim, not a proof. Checked against the actual
        back image (monori.server.app.main:app) run with no MONORI_DATABASE_URL
        set and a fresh empty SQLite file, which is the exact worst case this
        thread asked about: the file-based path with no Postgres at all.
        GET /openapi.json answered 200 with the full schema. Checked further
        against server/app/main.py itself: no on_event("startup") or lifespan
        handler opens a connection, and the only middleware touching the
        database (record_api_usage) wraps its call in contextlib.suppress, so
        an unreachable database cannot turn a /openapi.json answer into a
        timeout. That is why this is safe as a restart-triggering liveness
        check, not just a readiness check.
        """
        for mode, containers in self.rendered.items():
            for kind in PROBES:
                probe = _g(containers["back"][kind])
                path = cast("str", _g(probe["httpGet"])["path"])
                assert not path.startswith("/api/"), (
                    f"{mode}/back {kind} probes {path}, which hits the database"
                )

    def test_front_uses_tcp_because_it_has_no_health_route(self) -> None:
        """Front answers GET / from a catch-all SPA fallback, so HTTP lies there."""
        for mode, containers in self.rendered.items():
            for kind in PROBES:
                probe = _g(containers["front"][kind])
                assert "tcpSocket" in probe, (
                    f"{mode}/front {kind} became an HTTP probe; the front image "
                    "serves no health route and the SPA fallback would mask a "
                    "broken bundle"
                )

    def test_front_probe_targets_a_resolvable_port_key(self) -> None:
        """The front tcpSocket must name a port the container actually declares.

        back/sync parameterise their port via values; the front image listens on
        a fixed 8000 and the probe references the named `http` port, which only
        resolves against a containerPort named http. If the containerPort rename
        or removal slips in, the front probes would target an unresolvable name.
        Pin the numeric value too, so a change to the fixed literal (which would
        desync the Service targetPort and the image's real listener) is caught.
        """
        for mode, containers in self.rendered.items():
            for kind in PROBES:
                probe = _g(containers["front"][kind])
                target = _g(probe["tcpSocket"])["port"]
                declared = {
                    cast("str", _g(entry).get("name")): _g(entry).get("containerPort")
                    for entry in _l(containers["front"].get("ports") or [])
                }
                assert target in declared, (
                    f"{mode}/front {kind} targets {target!r}, not declared as a "
                    f"port name in {sorted(declared)}"
                )
                front_image_port = 8000
                assert declared.get("http") == front_image_port, (
                    f"{mode}/front http port is {declared.get('http')}, "
                    f"expected {front_image_port} "
                    "(matches the front image listener and the front Service)"
                )

    def test_sync_probes_the_route_upstream_checks(self) -> None:
        """Pin the parity with deploy/docker-compose.yml sync.healthcheck.test."""
        assert self.values["syncHealthPath"] == "/health"
        assert self.values["backHealthPath"] == "/openapi.json"

    def test_liveness_is_not_tighter_than_readiness(self) -> None:
        """Faster liveness than readiness restarts on a transient stall."""
        for mode, containers in self.rendered.items():
            for name, container in containers.items():
                assert cast("int", _g(container["livenessProbe"])["periodSeconds"]) >= cast(
                    "int", _g(container["readinessProbe"])["periodSeconds"]
                ), f"{mode}/{name} liveness polls faster than readiness"

    def test_service_wiring_still_resolves(self) -> None:
        """Each Service must still select its workload and resolve its port name.

        Two silent-breakage paths live here. The Services select on the `app`
        label while the Deployments carry it through pod template labels, and they
        target the `http` port name, which only resolves against a named
        containerPort. Renaming either breaks routing while every probe keeps
        passing. The Service names are also not the Deployment names, so the
        mapping is spelled out instead of derived. Checked in both render modes,
        not just one, so a containerPort rename that only lands in one mode still
        fails the test for the mode it would otherwise skip.
        """
        helm = shutil.which("helm")
        assert helm is not None
        for mode in self.rendered:
            result = command(
                [
                    helm,
                    "template",
                    RELEASE,
                    CHART,
                    "--namespace",
                    NAMESPACE,
                    *self.mode_args[mode],
                ],
                timeout=180,
            )
            documents = [
                document
                for document in yaml.safe_load_all(result.stdout)
                if isinstance(document, dict)
            ]
            services: dict[str, object] = {}
            deployments: dict[str, object] = {}
            for document in documents:
                if document["kind"] == "Service":
                    services[str(_g(document["metadata"])["name"])] = document
                elif document["kind"] == "Deployment":
                    deployments[str(_g(document["metadata"])["name"])] = document

            containers = self.rendered[mode]
            for service_name, deployment_name, container_name in SERVICE_OWNERS:
                service = _g(services[service_name])
                deployment = _g(deployments[deployment_name])
                assert containers[container_name]["name"] == container_name

                selector = _g(_g(service["spec"])["selector"])
                labels = _g(_g(_g(_g(deployment["spec"])["template"])["metadata"])["labels"])
                assert selector.items() <= labels.items(), (
                    f"{mode}: Service {service_name} selects {selector}, but "
                    f"{deployment_name} pods carry {labels}"
                )

                named = {
                    str(_g(entry)["name"])
                    for entry in _l(containers[container_name].get("ports") or [])
                    if "name" in _g(entry)
                }
                for port in _l(_g(service["spec"])["ports"]):
                    assert _g(port)["targetPort"] in named, (
                        f"{mode}: Service {service_name} targets "
                        f"{_g(port)['targetPort']!r}, container {container_name} "
                        f"names {sorted(named)}"
                    )

    def test_sync_service_port_follows_the_values_knob(self) -> None:
        """SyncHealthPort is the single knob; the Service and MONORI_SYNC_URL obey it.

        The sync Service port and the MONORI_SYNC_URL literal used to hard-code
        8010 independently of syncHealthPort. If the image moved its listener
        the values knob would update the container/probe but leave the Service
        and the back->sync URL pointing at the old port. Both now read the value.
        Checked in both render modes, the same two the rest of this class renders,
        so a divergence that only appears under one of them cannot slip past just
        because of which mode this test happened to render.
        """
        port = self.values["syncHealthPort"]
        assert port, "syncHealthPort is empty"
        helm = shutil.which("helm")
        assert helm is not None
        for mode in self.mode_args:
            result = command(
                [
                    helm,
                    "template",
                    RELEASE,
                    CHART,
                    "--namespace",
                    NAMESPACE,
                    *self.mode_args[mode],
                ],
                timeout=180,
            )
            services: dict[str, object] = {}
            containers: dict[str, object] = {}
            for document in yaml.safe_load_all(result.stdout):
                if isinstance(document, dict) and document.get("kind") == "Service":
                    services[str(_g(document["metadata"])["name"])] = document
                elif isinstance(document, dict) and document.get("kind") == "Deployment":
                    pod = _g(_g(_g(document["spec"])["template"])["spec"])
                    for container in _l(pod["containers"]):
                        node = _g(container)
                        if node["name"] == "back":
                            containers["back"] = node
            assert "back" in containers, (
                f"{mode}: the render has no 'back' container, so this test "
                "cannot check MONORI_SYNC_URL"
            )
            sync_service = _g(services["monori-sync"])
            sync_ports = _l(_g(sync_service["spec"])["ports"])
            assert _g(sync_ports[0])["port"] == port, (
                f"{mode}: monori-sync Service port does not follow syncHealthPort={port}"
            )
            env = _l(_g(containers["back"])["env"])
            url = next(
                _g(entry)["value"] for entry in env if _g(entry)["name"] == "MONORI_SYNC_URL"
            )
            assert url == f"http://monori-sync:{port}", (
                f"{mode}: MONORI_SYNC_URL {url!r} does not follow syncHealthPort={port}"
            )


if __name__ == "__main__":
    unittest.main()
