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
from typing import ClassVar, cast, override

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/grafana"
RELEASE = "kube-prometheus-stack"
NAMESPACE = "grafana"
HEALTH_PATH = "/healthz"

WATCHER_HEALTH_PORT = {
    "grafana-sc-dashboard": 8084,
    "grafana-sc-datasources": 8082,
}
WATCHERS = tuple(WATCHER_HEALTH_PORT)


def _deployment_pod_spec(document: dict[str, object]) -> dict[str, object]:
    """Return the pod spec block of one rendered Deployment document."""
    spec = cast("dict[str, object]", document["spec"])
    template = cast("dict[str, object]", spec["template"])
    return cast("dict[str, object]", template["spec"])


def _probe_port(value: object) -> int:
    """Return a probe's httpGet.port as an int, regardless of how it rendered.

    Today Helm renders it as a YAML integer, but the value reaches the
    template through a `default` fallback chain rather than a literal, so
    nothing structurally prevents a string someday. Comparing types directly
    would silently pass or fail on a type change; this fails loudly instead.
    """
    if isinstance(value, bool):
        msg = f"probe port rendered a bool: {value!r}"
        raise TypeError(msg)
    if isinstance(value, int):
        return value
    msg = f"probe port rendered {value!r} ({type(value).__name__}), want an int"
    raise TypeError(msg)


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class GrafanaSidecarProbeTests(unittest.TestCase):
    """The enabled watchers must be probed, and probed on their own listener."""

    documents: ClassVar[list[dict[str, object]]] = []
    pods: ClassVar[list[dict[str, object]]] = []

    @classmethod
    @override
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
            document for document in yaml.safe_load_all(result.stdout) if isinstance(document, dict)
        ]
        cls.pods = [
            _deployment_pod_spec(document)
            for document in cls.documents
            if document.get("kind") == "Deployment"
            and cast("dict[str, object]", document["metadata"])["name"] == f"{RELEASE}-grafana"
        ]

    def containers(self) -> dict[str, dict[str, object]]:
        """Map container name to spec for the enabled watchers."""
        assert len(self.pods) == 1, "expected exactly one grafana pod template"
        pod = self.pods[0]
        containers = {
            container["name"]: container
            for container in cast("list[dict[str, object]]", pod["containers"])
        }
        return {name: containers[name] for name in WATCHERS if name in containers}

    def probe(self, container: dict[str, object], kind: str) -> dict[str, object]:
        """Return one rendered probe block of a container."""
        return cast("dict[str, object]", container[kind])

    def probe_http_get(self, container: dict[str, object], kind: str) -> dict[str, object]:
        """Return the httpGet dial block of one rendered probe."""
        return cast("dict[str, object]", self.probe(container, kind)["httpGet"])

    def env_entries(self, container: dict[str, object]) -> list[dict[str, object]]:
        """Return the rendered env entries (empty when absent)."""
        return cast("list[dict[str, object]]", container.get("env", []))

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
                probe = self.probe(container, kind)
                assert list(probe), f"{name} {kind} is empty"
                assert "httpGet" in probe, f"{name} {kind} is not an httpGet"
                http = self.probe_http_get(container, kind)
                assert http["path"] == HEALTH_PATH, f"{name} {kind} path"

    def test_probe_port_matches_the_listeners_own_health_port(self) -> None:
        """Each watcher's probe has to dial its own HEALTH_PORT, not a sibling's.

        The port is rendered as a YAML integer today, but the chart reaches it
        through Helm's `default` fallback chain, not a literal that can never
        change type; `_probe_port` pins the comparison to a numeric port rather
        than letting "8084" == 8084 decide.
        """
        for name, container in self.containers().items():
            health = {
                entry["name"]: entry.get("value")
                for entry in self.env_entries(container)
                if entry["name"] == "HEALTH_PORT"
            }
            want = WATCHER_HEALTH_PORT[name]
            assert health.get("HEALTH_PORT") == str(want), (
                f"{name} HEALTH_PORT is {health.get('HEALTH_PORT')!r}, want {want}"
            )
            for kind in ("readinessProbe", "livenessProbe"):
                got = self.probe_http_get(container, kind)["port"]
                assert _probe_port(got) == want, f"{name} {kind}"

    def test_watchers_do_not_share_a_health_listener(self) -> None:
        """One Pod network namespace; a shared port collides on the second bind.

        k8s-sidecar 2.x runs a stdlib ThreadingHTTPServer (no SO_REUSEPORT), so
        two watchers bound to one port would race and the loser would silently
        lose its /healthz listener. Each watcher therefore pins its own port.
        """
        for name, container in self.containers().items():
            assert container["name"] == name
        ports = [
            self.probe_http_get(container, "readinessProbe")["port"]
            for container in self.containers().values()
        ]
        assert len(set(ports)) == len(ports), f"watchers share a readiness listener port: {ports}"

    def test_health_port_does_not_collide_with_the_grafana_container(self) -> None:
        """Each watcher's own listener must not collide with the grafana container.

        Upstream now renders a containerPort block for both watchers, so kube-linter
        no longer flags them as unprobed. The remaining risk is a watcher that
        reuses a grafana container port (3000, 6060, 9094) as its HEALTH_PORT.
        """
        grafana = next(
            container
            for pod in self.pods
            for container in cast("list[dict[str, object]]", pod["containers"])
            if container["name"] == "grafana"
        )
        grafana_ports = {
            cast("int", port["containerPort"])
            for port in cast("list[dict[str, object]]", grafana.get("ports", []))
        }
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
                    annotations = document["spec"]["template"]["metadata"]["annotations"]
                    return str(annotations.get("checksum/config"))
            msg = "grafana deployment not rendered"
            raise AssertionError(msg)

        expected_port = WATCHER_HEALTH_PORT["grafana-sc-dashboard"]
        other_watcher_ports = {
            port for name, port in WATCHER_HEALTH_PORT.items() if name != "grafana-sc-dashboard"
        }
        assert expected_port not in other_watcher_ports, (
            f"grafana-sc-dashboard HEALTH_PORT={expected_port} collides with "
            f"another watcher's own listener port {sorted(other_watcher_ports)}; "
            "that is a real listener collision to fix, not a checksum problem"
        )
        assert checksum(str(expected_port)) == checksum("8086"), (
            "checksum/config now follows the sidecar HEALTH_PORT: this change would "
            "roll on its own, so update the comment in charts/grafana/values.yaml"
        )

    def test_liveness_is_not_tighter_than_readiness(self) -> None:
        """Every restart-triggering knob must stay looser than readiness's.

        Checking only periodSeconds and timeoutSeconds leaves two other ways to
        make liveness react faster than readiness: a lower failureThreshold
        tolerates fewer consecutive failures before a restart, and a lower
        initialDelaySeconds starts the restart-triggering clock sooner. Either
        one alone would restart on a transient stall -- the exact failure this
        test is meant to catch -- while period/timeout stay green. Kubernetes
        defaults failureThreshold/initialDelaySeconds to 1/0 when the field is
        omitted, so a missing field has to be read as that default, not skipped.
        """
        defaults = {
            "periodSeconds": 10,
            "timeoutSeconds": 1,
            "failureThreshold": 1,
            "initialDelaySeconds": 0,
        }

        def field(probe: dict[str, object], key: str) -> int:
            value = probe.get(key)
            return defaults[key] if value is None else cast("int", value)

        for name, container in self.containers().items():
            live = self.probe(container, "livenessProbe")
            ready = self.probe(container, "readinessProbe")
            for key in ("periodSeconds", "timeoutSeconds", "failureThreshold"):
                assert field(live, key) >= field(ready, key), (
                    f"{name} liveness {key} is {field(live, key)}, "
                    f"readiness is {field(ready, key)}: liveness reacts faster "
                    "than readiness and restarts on a transient stall"
                )
            assert field(live, "initialDelaySeconds") >= field(ready, "initialDelaySeconds"), (
                f"{name} liveness starts checking after {field(live, 'initialDelaySeconds')}s, "
                f"readiness after {field(ready, 'initialDelaySeconds')}s: liveness can restart "
                "the container before readiness ever had a chance to pull it from rotation"
            )

    def test_shared_sidecar_probes_stay_empty(self) -> None:
        """Guard the CodeRabbit init-mode finding: no shared probe pair in values.

        The vendored _pod.tpl copies .Values.sidecar.livenessProbe /
        .Values.sidecar.readinessProbe into the init-sc-dashboard and
        init-sc-datasources containers when initDashboards / initDatasources
        is true. Kubernetes rejects livenessProbe or readinessProbe on a regular
        init container that does not set restartPolicy: Always (not set by
        default in this chart), so a shared pair would make the Pod
        uncreatable in init mode. The enabled watchers keep their own
        per-sidecar pair; the shared hooks must stay empty.
        """
        values = yaml.safe_load((ROOT / "charts" / "grafana" / "values.yaml").read_text())
        sidecar = values["grafana"]["sidecar"]
        assert "livenessProbe" not in sidecar, (
            "grafana.sidecar.livenessProbe re-added: it will be copied into init "
            "containers when init mode is enabled and the API will reject the Pod"
        )
        assert "readinessProbe" not in sidecar, (
            "grafana.sidecar.readinessProbe re-added: same init-container risk as livenessProbe"
        )

    def test_per_sidecar_probe_override_survives_chart_bump(self) -> None:
        """The vendored _pod.tpl must keep the per-sidecar probe override.

        If a future grafana subchart bump replaces the vendored _pod.tpl with
        an upstream version that drops the per-sidecar probe fallback, the
        watchers' per-sidecar livenessProbe/readinessProbe (set in values.yaml)
        will not be rendered into the containers at all. This test asserts the
        override is still present in the vendored file, then cross-checks the
        live render: a bump that reverts the patch would also drop the rendered
        probes, so asserting the watchers still get their per-sidecar pair
        end-to-end covers both directions of drift.
        """
        pod_tpl = ROOT / "charts" / "grafana" / "charts" / "grafana" / "templates" / "_pod.tpl"
        text = pod_tpl.read_text()
        assert (
            "default .Values.sidecar.livenessProbe .Values.sidecar.dashboards.livenessProbe" in text
        ), (
            "vendored _pod.tpl no longer contains the per-sidecar probe fallback; "
            "the watcher probes defined in values.yaml will silently disappear"
        )
        for name, container in self.containers().items():
            assert container.get("readinessProbe"), (
                f"{name} lost its readiness probe; the vendored override is gone"
            )
            assert container.get("livenessProbe"), (
                f"{name} lost its liveness probe; the vendored override is gone"
            )

    def test_declared_container_port_requires_a_probe(self) -> None:
        """The declared `health` containerPort and the watcher's probe must agree.

        Upstream's vendored _pod.tpl originally added `ports: [containerPort:
        HEALTH_PORT]` gated only on `HEALTH_PORT` being set, while the probe
        pair next to it kept falling back to the shared
        `.Values.sidecar.*Probe` hook (empty in this release, see
        test_shared_sidecar_probes_stay_empty). A watcher left enabled while
        its own probe pair was removed would then keep publishing the port
        with nothing probing it: kube-linter stops flagging it as
        unprobed/unlisted, and the port silently lands on the default the
        image falls back to instead -- 8080, already used by the in-pod
        alert-graphs gateway in this same Pod network namespace. The template
        now gates the containerPort block on the probe actually resolving, so
        port and probe fall back together. This test renders with the
        per-sidecar probe pair removed and asserts the port declaration
        disappears with it, which the old template did not do.
        """
        helm = shutil.which("helm")
        assert helm is not None
        for watcher, sidecar in (
            ("grafana-sc-dashboard", "dashboards"),
            ("grafana-sc-datasources", "datasources"),
        ):
            with self.subTest(watcher=watcher):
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
                        f"grafana.sidecar.{sidecar}.livenessProbe=null",
                        "--set",
                        f"grafana.sidecar.{sidecar}.readinessProbe=null",
                    ],
                    timeout=180,
                )
                documents = [
                    document
                    for document in yaml.safe_load_all(result.stdout)
                    if isinstance(document, dict)
                ]
                pods = [
                    document["spec"]["template"]["spec"]
                    for document in documents
                    if document.get("kind") == "Deployment"
                    and document["metadata"]["name"] == f"{RELEASE}-grafana"
                ]
                assert len(pods) == 1, "expected exactly one grafana pod template"
                container = next(c for c in pods[0]["containers"] if c["name"] == watcher)
                assert not container.get("livenessProbe"), (
                    f"{watcher} still has a liveness probe after nulling it; "
                    "this render does not actually test the fallback case"
                )
                assert not container.get("readinessProbe"), (
                    f"{watcher} still has a readiness probe after nulling it; "
                    "this render does not actually test the fallback case"
                )
                declared = [port.get("name") for port in container.get("ports", [])]
                assert "health" not in declared, (
                    f"{watcher} still declares a `health` containerPort while "
                    "probing is off: the port falls back to the image's 8080 "
                    "default, which this pod already binds for the in-pod "
                    "alert-graphs gateway, and kube-linter would stop flagging "
                    "it as unlisted"
                )

    def test_probe_requires_the_health_port_it_dials(self) -> None:
        """Reverse direction of the containerPort/probe gate: no HEALTH_PORT, no probe.

        The port block and the probe pair now share one gate (a probe renders
        only with HEALTH_PORT set, and the port declaration renders only with
        the probe), so neither can appear without the other. A watcher whose
        probe pair resolves (its own, or a re-added shared .Values.sidecar.*Probe
        hook) but whose HEALTH_PORT is absent would otherwise keep a probe whose
        own port comes from the probe map itself, which has nothing to do with
        what the watcher actually binds -- the sidecar defaults to 8080, the
        pod's alert-graphs gateway port, the same collision this whole patch
        exists to avoid. This renders with each watcher's own HEALTH_PORT nulled
        and asserts its probe pair disappears with it. Uses --set rather than a
        temp override file: a second --values file whose top level repeats this
        chart's own dependency name (`grafana`) is silently dropped by Helm's
        subchart key-stripping, so an override written that way is a no-op and
        would make every assertion below pass vacuously.
        """
        helm = shutil.which("helm")
        assert helm is not None
        for watcher, sidecar in (
            ("grafana-sc-dashboard", "dashboards"),
            ("grafana-sc-datasources", "datasources"),
        ):
            with self.subTest(watcher=watcher):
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
                        f"grafana.sidecar.{sidecar}.env.HEALTH_PORT=null",
                    ],
                    timeout=180,
                )
                documents = [
                    document
                    for document in yaml.safe_load_all(result.stdout)
                    if isinstance(document, dict)
                ]
                pods = [
                    document["spec"]["template"]["spec"]
                    for document in documents
                    if document.get("kind") == "Deployment"
                    and document["metadata"]["name"] == f"{RELEASE}-grafana"
                ]
                assert len(pods) == 1, "expected exactly one grafana pod template"
                container = next(c for c in pods[0]["containers"] if c["name"] == watcher)
                health_port_entries = {
                    entry["name"]: entry.get("value")
                    for entry in container.get("env", [])
                    if entry["name"] == "HEALTH_PORT"
                }
                assert health_port_entries.get("HEALTH_PORT") in (None, ""), (
                    f"{watcher} kept a real HEALTH_PORT "
                    f"({health_port_entries.get('HEALTH_PORT')!r}) despite the "
                    "--set null: this render is not testing the fallback case"
                )
                assert not container.get("livenessProbe"), (
                    f"{watcher} still has a liveness probe with no HEALTH_PORT: "
                    "the port pair and the probe pair must share one gate"
                )
                assert not container.get("readinessProbe"), (
                    f"{watcher} still has a readiness probe with no HEALTH_PORT: "
                    "the port pair and the probe pair must share one gate"
                )
                declared = [port.get("name") for port in container.get("ports", [])]
                assert "health" not in declared, (
                    f"{watcher} still declares a `health` containerPort with no "
                    "HEALTH_PORT, which cannot be right"
                )


if __name__ == "__main__":
    unittest.main()
