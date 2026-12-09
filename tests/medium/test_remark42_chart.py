"""Offline contract checks for the Remark42 chart's pod behavior."""

import subprocess
import unittest
from pathlib import Path
from typing import ClassVar, cast, override

import yaml

ROOT = Path(__file__).resolve().parents[2]


class Remark42ChartRenderTests(unittest.TestCase):
    """Render the chart once and check its pod, claim and service contracts."""

    objects: ClassVar[list[dict[str, object]]]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        rendered = subprocess.run(
            [
                "helm",
                "template",
                "remark42",
                str(ROOT / "charts/remark42"),
                "--namespace",
                "remark42",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        cls.objects = [obj for obj in yaml.safe_load_all(rendered) if isinstance(obj, dict)]

    def test_deployment_health_and_service_account_contract(self) -> None:
        deployment = next(obj for obj in self.objects if obj["kind"] == "Deployment")
        pod = self.pod_spec(deployment)
        assert not pod["automountServiceAccountToken"]
        container = self.main_container(pod)
        for name in ("livenessProbe", "readinessProbe"):
            probe = cast("dict[str, object]", container[name])
            assert probe["httpGet"] == {"path": "/ping", "port": "http"}
        assert "hostNetwork" not in pod
        node_selector = cast("dict[str, object]", pod["nodeSelector"])
        assert node_selector["kubernetes.io/hostname"] == "socrat-1"
        env_map = {
            cast("str", item["name"]): item["value"]
            for item in cast("list[dict[str, object]]", container["env"])
        }
        assert env_map["HTTPS_PROXY"] == "http://127.0.0.1:18443"
        assert env_map["NO_PROXY"] == "127.0.0.1,localhost"

    @staticmethod
    def pod_spec(deployment: dict[str, object]) -> dict[str, object]:
        """Return the pod spec of one rendered Deployment."""
        template = cast(
            "dict[str, object]", cast("dict[str, object]", deployment["spec"])["template"]
        )
        return cast("dict[str, object]", template["spec"])

    @staticmethod
    def main_container(pod: dict[str, object]) -> dict[str, object]:
        """Return the remark42 main container of one pod spec."""
        containers = cast("list[dict[str, object]]", pod["containers"])
        return next(item for item in containers if item["name"] == "remark42")

    def test_existing_data_and_service_contract_remains_intact(self) -> None:
        deployment = next(obj for obj in self.objects if obj["kind"] == "Deployment")
        pod = self.pod_spec(deployment)
        container = self.main_container(pod)
        volumes = cast("list[dict[str, object]]", pod["volumes"])
        assert volumes[0]["persistentVolumeClaim"] == {"claimName": "remark42-data"}
        claim = next(obj for obj in self.objects if obj["kind"] == "PersistentVolumeClaim")
        claim_spec = cast("dict[str, object]", claim["spec"])
        assert claim_spec["storageClassName"] == "nfs-shared"
        assert claim_spec["accessModes"] == ["ReadWriteOnce"]
        mounts = cast("list[dict[str, object]]", container["volumeMounts"])
        assert [(mount["mountPath"], mount["subPath"]) for mount in mounts] == [
            ("/srv/var", "data"),
            ("/srv/web/remark.css", "remark.css"),
        ]
        service = next(obj for obj in self.objects if obj["kind"] == "Service")
        service_spec = cast("dict[str, object]", service["spec"])
        assert service_spec["selector"] == {"app": "remark42"}
        service_ports = cast("list[dict[str, object]]", service_spec["ports"])
        assert service_ports[0]["targetPort"] == "http"


if __name__ == "__main__":
    unittest.main()
