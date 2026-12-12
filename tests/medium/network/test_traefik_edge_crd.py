"""Read-only Helm render contracts for the scoped VPS CRD provider."""

import subprocess
import unittest
from pathlib import Path
from typing import ClassVar, TypedDict, cast, override

import yaml

ROOT = Path(__file__).resolve().parents[3]

TRANSIT_SERVICE_PORT = 32087
HEALTH_CHECK_PORT = 19090


class Metadata(TypedDict, total=False):
    """Resource metadata fields consumed by these contracts."""

    name: str
    namespace: str
    annotations: dict[str, str]


class Probe(TypedDict):
    """Named HTTP probe reading a declared port."""

    httpGet: dict[str, str]


class ProviderContainer(TypedDict, total=False):
    """Traefik provider container as rendered by the chart."""

    args: list[str]
    ports: list[dict[str, object]]
    readinessProbe: Probe
    livenessProbe: Probe


class Containers(TypedDict):
    """Container list of the rendered provider pod."""

    containers: list[ProviderContainer]


class PodSpec(TypedDict):
    """Pod-spec fields carrying the provider container list."""

    spec: Containers


class PodTemplate(TypedDict):
    """Deployment pod template under the render."""

    template: PodSpec


class IpAllowList(TypedDict, total=False):
    """Middleware allow-list sources, without any strategy override."""

    sourceRange: list[str]
    ipStrategy: object


class MiddlewareSpec(TypedDict, total=False):
    """Middleware spec consumed by the VPN gate contract."""

    ipAllowList: IpAllowList


class BackendPort(TypedDict):
    """Numeric backend service port."""

    number: int


class IngressPath(TypedDict, total=False):
    """One ingress path bound to a backend service port."""

    pathType: str
    backend: dict[str, dict[str, BackendPort]]


class PathList(TypedDict):
    """Path list under one ingress rule."""

    paths: list[IngressPath]


class HttpRule(TypedDict):
    """HTTP block of an ingress rule."""

    http: PathList


class IngressSpec(TypedDict, total=False):
    """Ingress spec consumed by the routing contracts."""

    rules: list[HttpRule]


class RbacRule(TypedDict, total=False):
    """One Role rule scoping verbs to named resources."""

    verbs: list[str]
    resources: list[str]


class RenderedDoc(TypedDict, total=False):
    """One Helm-rendered manifest consumed by these contracts."""

    kind: str
    metadata: Metadata
    spec: object
    rules: list[RbacRule]


class DeploymentDoc(TypedDict, total=False):
    """Deployment render with its provider pod template."""

    kind: str
    metadata: Metadata
    spec: PodTemplate


class MiddlewareDoc(TypedDict, total=False):
    """Middleware render with its allow-list spec."""

    kind: str
    metadata: Metadata
    spec: MiddlewareSpec


class IngressDoc(TypedDict, total=False):
    """Ingress render with its routing rules."""

    kind: str
    metadata: Metadata
    spec: IngressSpec


class EdgeCrdTests(unittest.TestCase):
    """Helm-rendered contracts for the scoped VPS CRD provider."""

    resources: ClassVar[list[RenderedDoc]]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        output = subprocess.check_output(
            [
                "helm",
                "template",
                "traefik-edge",
                str(ROOT / "charts/traefik-edge"),
                "-n",
                "traefik-edge",
            ],
            text=True,
        )
        cls.resources = [
            cast("RenderedDoc", d) for d in yaml.safe_load_all(output) if isinstance(d, dict)
        ]

    def test_health_probes_use_declared_named_health_port(self) -> None:
        deployment = cast(
            "DeploymentDoc", next(d for d in self.resources if d["kind"] == "Deployment")
        )
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        health = next(port for port in container["ports"] if port["name"] == "health")
        assert health["containerPort"] == HEALTH_CHECK_PORT
        assert "hostPort" not in health
        assert container["readinessProbe"]["httpGet"]["port"] == "health"
        assert container["livenessProbe"]["httpGet"]["port"] == "health"

    def test_staged_reader_probes_the_configured_controller_listener(self) -> None:
        output = subprocess.check_output(
            [
                "helm",
                "template",
                "traefik-edge",
                str(ROOT / "charts/traefik-edge"),
                "-f",
                str(ROOT / "deploy/public-web/entrances.yaml"),
                "--set",
                "nlLoopback.enabled=true,nlPublicTCP.stage=true,nlPublicTCP.stageReader=true",
                "--set",
                "healthPort=19123",
            ],
            text=True,
        )
        pods = {
            doc["metadata"]["name"]: doc["spec"]["template"]["spec"]["containers"][0]
            for doc in yaml.safe_load_all(output)
            if doc and doc["kind"] == "Deployment"
        }
        reader = pods["nl-staged-reader"]
        check = reader["readinessProbe"]["exec"]["command"][-1]
        controller_address = "127.0.0.1:19123"
        reader_address = "127.0.0.1:19447"
        assert (
            f"--entrypoints.health.address={controller_address}/tcp" in pods["traefik-edge"]["args"]
        )
        assert f"--entrypoints.health.address={reader_address}/tcp" in reader["args"]
        urls = [word for word in check.split() if word.startswith("http://")]
        assert urls == [f"http://{controller_address}/ping", f"http://{reader_address}/ping"]

    def test_provider_is_namespace_and_label_scoped(self) -> None:
        d = cast("DeploymentDoc", next(d for d in self.resources if d["kind"] == "Deployment"))
        args = d["spec"]["template"]["spec"]["containers"][0]["args"]
        assert "--providers.kubernetescrd=true" in args
        assert "--providers.kubernetescrd.namespaces=argocd" in args
        assert (
            "--providers.kubernetescrd.labelselector=homelab.alchemmist.xyz/edge-transport=argocd"
            in args
        )
        assert "--providers.kubernetescrd.allowcrossnamespace=false" in args
        assert "--providers.kubernetescrd.allowexternalnameservices=false" in args
        assert "--providers.kubernetescrd.disableclusterscoperesources=true" in args
        assert "--serverstransport.insecureskipverify=true" not in args

    def test_vpn_middleware_uses_existing_discovery_without_wider_watches(self) -> None:
        m = cast(
            "MiddlewareDoc",
            next(
                d
                for d in self.resources
                if d["kind"] == "Middleware"
                and d["metadata"]["name"] == "traefik-edge-vpn-msk-only"
            ),
        )
        assert m["metadata"]["namespace"] == "argocd"
        assert m["spec"]["ipAllowList"]["sourceRange"] == [
            "10.250.0.40/32",
            "127.0.0.1/32",
        ]
        assert "ipStrategy" not in m["spec"]["ipAllowList"]
        transit_meta = cast(
            "IngressDoc",
            next(
                d
                for d in self.resources
                if d["kind"] == "Ingress" and d["metadata"]["name"] == "traefik-edge-trojan-transit"
            ),
        )
        assert (
            transit_meta["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/router.middlewares"
            ]
            == "argocd-traefik-edge-vpn-msk-only@kubernetescrd"
        )

    def test_only_trojan_path_is_gated_not_subscription_or_panel(self) -> None:
        ingress = cast(
            "IngressDoc",
            next(
                d
                for d in self.resources
                if d["kind"] == "Ingress" and d["metadata"]["name"] == "traefik-edge-vpn"
            ),
        )
        paths = ingress["spec"]["rules"][0]["http"]["paths"]
        assert {p["backend"]["service"]["port"]["number"] for p in paths} == {
            18082,
            12096,
        }
        assert (
            "traefik.ingress.kubernetes.io/router.middlewares"
            not in ingress["metadata"]["annotations"]
        )
        transit = cast(
            "IngressDoc",
            next(
                d
                for d in self.resources
                if d["kind"] == "Ingress" and d["metadata"]["name"] == "traefik-edge-trojan-transit"
            ),
        )
        paths = transit["spec"]["rules"][0]["http"]["paths"]
        assert len(paths) == 1
        assert paths[0]["backend"]["service"]["port"]["number"] == TRANSIT_SERVICE_PORT
        assert paths[0]["pathType"] == "Exact"

    def test_new_rbac_is_argocd_read_only_and_not_cluster_wide(self) -> None:
        roles = [
            d
            for d in self.resources
            if d["kind"] == "Role" and d["metadata"]["name"] == "traefik-edge-crd"
        ]
        assert len(roles) == 1
        assert roles[0]["metadata"]["namespace"] == "argocd"
        for rule in roles[0]["rules"]:
            assert set(rule["verbs"]) == {"get", "list", "watch"}
            assert "*" not in rule["resources"]
        assert not any(
            d["kind"] == "ClusterRole" and d["metadata"]["name"].endswith("-crd")
            for d in self.resources
        )


if __name__ == "__main__":
    unittest.main()
