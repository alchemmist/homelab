"""Offline workload configuration tests for the 3x-ui chart."""

import importlib
import os
import shutil
import subprocess
import types
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, cast, override

if TYPE_CHECKING:
    import types

try:
    yaml: "types.ModuleType | None" = importlib.import_module("yaml")
except ImportError:
    yaml = None


CHART = Path(__file__).resolve().parents[3] / "charts/x-ui"
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")
PORT_NAME_MAX_CHARS = 15


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered document node to a mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one rendered document node to a list."""
    return cast("list[object]", value)


@unittest.skipUnless(HELM and yaml, "Helm and PyYAML are required for chart rendering")
class XuiWorkloadTests(unittest.TestCase):
    """Render the x-ui chart once and keep its reviewed workload shape pinned."""

    documents: ClassVar[list[dict[str, object]]]
    deployment: ClassVar["dict[str, object]"]
    pod: ClassVar["dict[str, object]"]
    containers: ClassVar["dict[str, object]"]
    volumes: ClassVar["dict[str, object]"]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        if HELM is None:
            message = "Helm is required for chart rendering"
            raise unittest.SkipTest(message)
        if yaml is None:
            message = "PyYAML is required for chart rendering"
            raise unittest.SkipTest(message)
        result = subprocess.run(
            [HELM, "template", "x-ui", str(CHART), "--namespace", "x-ui"],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.documents = [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]
        cls.deployment = next(item for item in cls.documents if item["kind"] == "Deployment")
        spec = _g(cls.deployment["spec"])
        template = _g(spec["template"])
        cls.pod = _g(template["spec"])
        cls.containers = {
            cast("str", _g(item)["name"]): _g(item) for item in _l(cls.pod["containers"])
        }
        cls.volumes = {
            cast("str", _g(item)["name"]): _g(_g(item)["hostPath"])
            for item in _l(cls.pod["volumes"])
        }

    def test_single_workload_cannot_create_concurrent_database_writers(self) -> None:
        """One replica-Recreate deployment keeps exactly one database writer."""
        assert [
            _g(_g(item)["metadata"])["name"]
            for item in self.documents
            if item["kind"] == "Deployment"
        ] == ["x-ui"]
        spec = _g(self.deployment["spec"])
        assert spec["replicas"] == 1
        assert spec["strategy"] == {"type": "Recreate"}
        assert set(self.containers) == {"primary"}
        assert self.pod["hostNetwork"]
        assert self.pod["dnsPolicy"] == "Default"
        assert self.pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-2"}

    def test_existing_database_and_runtime_paths_remain_isolated(self) -> None:
        """Host paths bind only the reviewed lab directories.

        2e3857a10 gates the warm return on the reviewed NL owning-host state,
        so the primary also bind-mounts the vpn-owner directory.
        """
        expected = {
            "primary": {
                "/etc/x-ui": "/srv/x-ui-lab/db",
                "/root/cert": "/srv/x-ui-lab/cert",
                "/root/.acme.sh": "/srv/x-ui-lab/acme",
                "/run/vpn-owner": "/var/lib/homelab-vpn-owner",
            },
        }
        for name, paths in expected.items():
            with self.subTest(container=name):
                mounts = _l(_g(self.containers[name])["volumeMounts"])
                assert {
                    cast("str", _g(mount)["mountPath"]): cast(
                        "str",
                        _g(self.volumes[cast("str", _g(mount)["name"])])["path"],
                    )
                    for mount in mounts
                } == paths
                database = next(mount for mount in mounts if _g(mount)["mountPath"] == "/etc/x-ui")
                assert _g(self.volumes[cast("str", _g(database)["name"])])["type"] == "Directory"

    def test_versions_and_probe_endpoints_are_preserved(self) -> None:
        """Image digests, ports and probe endpoints stay pinned."""
        expected = {
            "primary": (
                "1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b",
                "127.0.0.1",
                18082,
                12096,
                32087,
            ),
        }
        names: list[str] = []
        for name, (digest, host, panel, subscription, trojan) in expected.items():
            with self.subTest(container=name):
                container = _g(self.containers[name])
                assert container["image"] == "ghcr.io/mhsanaei/3x-ui@sha256:" + digest
                ports = {
                    cast("str", _g(port)["name"]): _g(port)["containerPort"]
                    for port in _l(container["ports"])
                }
                names.extend(ports)
                assert set(ports.values()) == {panel, subscription, trojan}
                for probe, endpoint in [
                    ("startupProbe", panel),
                    ("readinessProbe", trojan),
                ]:
                    socket = _g(_g(container[probe])["tcpSocket"])
                    assert socket["host"] == host
                    assert ports[cast("str", socket["port"])] == endpoint
        assert len(names) == len(set(names))
        assert all(len(name) <= PORT_NAME_MAX_CHARS for name in names)

    def test_service_selects_unified_pod_and_primary_ports(self) -> None:
        """The Service targets only the unified pod on its pinned ports."""
        service = next(item for item in self.documents if item["kind"] == "Service")
        spec = _g(self.deployment["spec"])
        template = _g(spec["template"])
        labels = _g(_g(template["metadata"])["labels"])
        assert _g(service["spec"])["selector"] == labels
        ports = {
            cast("str", _g(port)["name"]): _g(port)["containerPort"]
            for port in _l(_g(self.containers["primary"])["ports"])
        }
        assert {
            _g(port)["port"]: ports[cast("str", _g(port)["targetPort"])]
            for port in _l(_g(service["spec"])["ports"])
        } == {
            2053: 18082,
            2096: 12096,
            10443: 32087,
        }


if __name__ == "__main__":
    unittest.main()
