"""Admission evidence for the cats release hold and its runtime contracts."""

import copy
import pathlib
import subprocess
import unittest
from typing import cast, override

import yaml

from ci.quality.cats_admission import evaluate

KEPT_SYNC_STATUS = "Synced"


class AdmissionTest(unittest.TestCase):
    """Offline runtime evidence gadgets; each fixture is synthetic."""

    POD_V0 = "new"

    @override
    def setUp(self) -> None:
        self.sa: dict[str, object] = {
            "metadata": {"name": "cats", "namespace": "cats"},
            "automountServiceAccountToken": False,
        }
        self.pod: dict[str, object] = {
            "metadata": {"uid": self.POD_V0, "namespace": "cats"},
            "spec": {
                "serviceAccountName": "cats",
                "automountServiceAccountToken": False,
                "containers": [{"readinessProbe": {"httpGet": {"path": "/", "port": 5173}}}],
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        self.endpoint: dict[str, object] = {
            "conditions": {"ready": True},
            "targetRef": {"kind": "Pod", "namespace": "cats", "uid": self.POD_V0},
        }
        self.app: dict[str, object] = {"spec": {"syncPolicy": {"automated": {"enabled": False}}}}

    def result(self, pod: dict[str, object] | None = None) -> dict[str, object]:
        """Evaluate the fixture set against one optional replacement Pod."""
        return evaluate(self.sa, [pod or self.pod], [self.endpoint], self.app)

    def test_hold_is_independent_of_applied(self) -> None:
        assert self.result()["applied"]
        assert self.result()["held"]
        assert not self.result()["sync_authorized"]
        self.app = {}
        assert not self.result()["held"]
        assert self.result()["applied"]

    def test_runtime_gaps(self) -> None:
        for change in ("probe", "token", "ready", "uid", "account"):
            with self.subTest(change=change):
                pod = copy.deepcopy(self.pod)
                spec = cast("dict[str, object]", pod["spec"])
                if change == "probe":
                    containers = cast("list[dict[str, object]]", spec["containers"])
                    containers[0].pop("readinessProbe")
                elif change == "token":
                    spec["volumes"] = [{"projected": {"sources": [{"serviceAccountToken": {}}]}}]
                elif change == "ready":
                    pod["status"] = {}
                elif change == "uid":
                    metadata = cast("dict[str, object]", pod["metadata"])
                    metadata["uid"] = "old"
                else:
                    spec["serviceAccountName"] = "default"
                assert not self.result(pod)["applied"]

    def test_empty_and_missing_sa(self) -> None:
        assert not evaluate(self.sa, [], [], self.app)["applied"]
        self.sa = {}
        assert not self.result()["applied"]


class RepositoryShapesTest(unittest.TestCase):
    """Render only: runtime metadata below is synthetic, not cluster evidence."""

    def test_held_out_of_sync_and_adopted_chart(self) -> None:
        """Verify adoption with defaulted probe scheme in API snapshots."""
        root = pathlib.Path(__file__).resolve().parents[2]
        app = yaml.safe_load((root / "deploy/argocd/apps/cats.yaml").read_text())
        source = app["spec"]["source"]
        chart = root / source["path"]
        rendered = subprocess.run(
            [
                "helm",
                "template",
                source["helm"]["releaseName"],
                str(chart),
                "--namespace",
                app["spec"]["destination"]["namespace"],
                "-f",
                str(chart / source["helm"]["valueFiles"][0]),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        objects = {obj["kind"]: obj for obj in yaml.safe_load_all(rendered.stdout) if obj}
        app["status"] = {"sync": {"status": "OutOfSync"}}
        pod = copy.deepcopy(objects["Deployment"]["spec"]["template"])
        pod["metadata"].update(namespace="cats", uid="synthetic-adopted")
        pod["status"] = {"conditions": [{"type": "Ready", "status": "True"}]}
        endpoint = {
            "conditions": {"ready": True},
            "targetRef": {"kind": "Pod", "namespace": "cats", "uid": "synthetic-adopted"},
        }
        sa = objects["ServiceAccount"]
        held_pod = copy.deepcopy(pod)
        held_pod["spec"]["serviceAccountName"] = "default"
        held_pod["spec"].pop("automountServiceAccountToken")
        held_pod["spec"]["containers"][0].pop("readinessProbe")
        held = evaluate({}, [held_pod], [endpoint], app)
        assert held["held"]
        assert not held["applied"]
        adopted = evaluate(sa, [pod], [endpoint], app)
        assert adopted["held"]
        assert adopted["applied"]
        assert not adopted["sync_authorized"]
        pod["spec"]["containers"][0]["readinessProbe"]["httpGet"]["scheme"] = "HTTP"
        assert evaluate(sa, [pod], [endpoint], app)["applied"]
        for mutation in (
            {"scheme": "HTTPS"},
            {"host": "other.invalid"},
            {"httpHeaders": [{"name": "Host", "value": "other.invalid"}]},
        ):
            invalid = copy.deepcopy(pod)
            invalid["spec"]["containers"][0]["readinessProbe"]["httpGet"].update(mutation)
            assert not evaluate(sa, [invalid], [endpoint], app)["applied"]
        app["status"]["sync"]["status"] = KEPT_SYNC_STATUS
        assert evaluate(sa, [pod], [endpoint], app)["held"]


if __name__ == "__main__":
    unittest.main()
