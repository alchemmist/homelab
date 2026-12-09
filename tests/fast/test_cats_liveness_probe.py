"""cats Deployment has an liveness probe targeting the index page."""

import pathlib
import shutil
import unittest
from typing import ClassVar, cast, override

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]

CATS_APP_PORT = 5173


def _view(value: object) -> "dict[str, object]":
    """Return the rendered YAML mapping view of a probe value."""
    assert isinstance(value, dict)
    return cast("dict[str, object]", value)


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class CatsProbeTests(unittest.TestCase):
    """Helm-rendered liveness and readiness probes of the cats Deployment."""

    container: ClassVar["dict[str, object]"] = {}

    @classmethod
    @override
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
        for doc in yaml.safe_load_all(result.stdout):
            if isinstance(doc, dict) and doc.get("kind") == "Deployment":
                containers = doc["spec"]["template"]["spec"]["containers"]
                cls.container = next(c for c in containers if c["name"] == "cats")
        assert cls.container, "cats Deployment not rendered"

    def test_liveness_probe_targets_index(self) -> None:
        probe = _view(self.container["livenessProbe"])
        assert _view(probe["httpGet"])["path"] == "/"
        assert _view(probe["httpGet"])["port"] == CATS_APP_PORT

    def test_readiness_probe_still_present(self) -> None:
        probe = _view(self.container["readinessProbe"])
        assert _view(probe["httpGet"])["path"] == "/"
        assert _view(probe["httpGet"])["port"] == CATS_APP_PORT

    def test_liveness_is_not_tighter_than_readiness(self) -> None:
        liveness = _view(self.container["livenessProbe"])
        readiness = _view(self.container["readinessProbe"])
        liveness_period = cast("int", liveness["periodSeconds"])
        readiness_period = cast("int", readiness["periodSeconds"])
        liveness_timeout = cast("int", liveness["timeoutSeconds"])
        readiness_timeout = cast("int", readiness["timeoutSeconds"])
        assert liveness_period >= readiness_period
        assert liveness_timeout >= readiness_timeout


if __name__ == "__main__":
    unittest.main()
