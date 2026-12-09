"""cats Deployment has an liveness probe targeting the index page."""

import pathlib
import shutil
import unittest

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class CatsProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        helm = shutil.which("helm")
        assert helm is not None
        result = command(
            [
                helm,
                "template",
                "cats",
                str(ROOT / "charts" / "cats"),
                "--namespace",
                "cats",
            ],
            timeout=180,
        )
        cls.container: dict = {}
        for doc in yaml.safe_load_all(result.stdout):
            if isinstance(doc, dict) and doc.get("kind") == "Deployment":
                containers = doc["spec"]["template"]["spec"]["containers"]
                cls.container = next(c for c in containers if c["name"] == "cats")
        assert cls.container, "cats Deployment not rendered"

    def test_liveness_probe_targets_index(self) -> None:
        probe = self.container.get("livenessProbe")
        assert probe is not None, "cats lost its liveness probe"
        assert probe["httpGet"]["path"] == "/"
        assert probe["httpGet"]["port"] == 5173

    def test_readiness_probe_still_present(self) -> None:
        probe = self.container.get("readinessProbe")
        assert probe is not None, "cats lost its readiness probe"
        assert probe["httpGet"]["path"] == "/"
        assert probe["httpGet"]["port"] == 5173

    def test_liveness_is_not_tighter_than_readiness(self) -> None:
        liveness = self.container["livenessProbe"]
        readiness = self.container["readinessProbe"]
        assert liveness["periodSeconds"] >= readiness["periodSeconds"]
        assert liveness["timeoutSeconds"] >= readiness["timeoutSeconds"]


if __name__ == "__main__":
    unittest.main()
