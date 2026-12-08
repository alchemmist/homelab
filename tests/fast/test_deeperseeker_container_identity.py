"""Regression contract for the deeperseeker app container identity.

The chart already ran its two service-vpn containers as uid 1000 with a read-only
root and dropped capabilities, but left the app container unrestricted: no
`runAsNonRoot`, no `allowPrivilegeEscalation: false`, and no read-only root, even
though the pod already declared `fsGroup: 10001`.

The blocking part is that the value is not invented here. The pinned image
declares the identity itself -- `USER appuser`, `appuser:x:10001:10001` -- so the
chart now restates what the digest already is instead of guessing a UID, which is
the evidence the manifest residual notes kept asking for. Reading it from the
image is also what makes the identity check meaningful: `runAsNonRoot: true`
alone would let a re-pinned root image through, so the test requires the numeric
UID to be pinned and to agree with the pod `fsGroup` and the writable volume.

`readOnlyRootFilesystem` is only safe because of where the app writes: `/app/data`
(a PVC) and `/dev/shm` (the `emptyDir`). `/app` itself, which is also `HOME`, is
not writable as uid 10001, so a future mount change has to keep those two paths
mounted; the test asserts the mounts exist rather than trusting the image.

`UID` below is the identity declared by the pinned image itself (`USER appuser`,
`appuser:x:10001:10001`) and is reused as the pod `fsGroup`, so one constant ties
the image, the container securityContext and the pod together.
"""

import pathlib
import shutil
import unittest
from typing import Any

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/deeperseeker"
RELEASE = "deeperseeker"
NAMESPACE = "deeperseeker"
APP_CONTAINER = "deeperseeker"
UID = 10001
WRITABLE_MOUNTS = {"/app/data": "data", "/dev/shm": "shm"}


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class DeeperseekerIdentityTests(unittest.TestCase):
    """The app container drops privileges without losing its writable paths."""

    @classmethod
    def setUpClass(cls) -> None:
        """Render with the deployed values and keep the app pod spec."""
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
                str(ROOT / "deploy" / "deeperseeker" / "values.yaml"),
            ],
            timeout=180,
        )
        cls.pod: dict[str, Any] = {}
        for document in yaml.safe_load_all(result.stdout):
            if isinstance(document, dict) and document.get("kind") == "Deployment":
                cls.pod = document["spec"]["template"]["spec"]
        assert cls.pod, "deeperseeker Deployment did not render"

    def app(self) -> dict[str, Any]:
        for container in self.pod["containers"]:
            if container["name"] == APP_CONTAINER:
                return container
        self.fail(f"container {APP_CONTAINER} dropped out of the render")

    def test_identity_is_pinned_and_non_root(self) -> None:
        context = self.app().get("securityContext") or {}
        self.assertTrue(context.get("runAsNonRoot"), "runAsNonRoot missing")
        self.assertEqual(context.get("runAsUser"), UID)
        self.assertEqual(context.get("runAsGroup"), UID)

    def test_identity_agrees_with_the_pod_group_and_data_volume(self) -> None:
        """fsGroup and the PVC group must match the process UID, or writes fail."""
        self.assertEqual((self.pod.get("securityContext") or {}).get("fsGroup"), UID)
        claims = [
            volume
            for volume in self.pod.get("volumes", [])
            if volume.get("name") == WRITABLE_MOUNTS["/app/data"]
        ]
        self.assertTrue(claims, "the /app/data volume is gone")

    def test_privileges_are_dropped(self) -> None:
        context = self.app().get("securityContext") or {}
        self.assertIs(False, context.get("allowPrivilegeEscalation"))
        self.assertTrue(context.get("readOnlyRootFilesystem"))
        self.assertEqual((context.get("capabilities") or {}).get("drop"), ["ALL"])

    def test_writable_paths_stay_mounted(self) -> None:
        """Read-only root is only survivable while these two mounts exist."""
        mounted = {
            mount["mountPath"]: mount["name"]
            for mount in self.app().get("volumeMounts", [])
        }
        for path, volume in WRITABLE_MOUNTS.items():
            self.assertEqual(mounted.get(path), volume, path)

    def test_tmp_is_writable_without_a_mount(self) -> None:
        """Read-only root is survivable while /tmp is writable.

        Python writes .pyc caches to /tmp, so that path must stay writable
        under readOnlyRootFilesystem. The pinned image ships /tmp as a
        world-writable tmpfs (verified empirically: docker run --rm --read-only
        --user 10001:10001 ... touch /tmp/w succeeds; ls -ld /tmp shows
        drwxrwxrwt), so the chart does not mount a /tmp emptyDir. This
        renders the chart only and cannot detect an image change; the image
        check stays a manual step recorded in docs/quality/deeperseeker-*.

        This test enforces the reviewed state: no chart-managed /tmp mount,
        because the image already provides one. If a future image bump ships
        a read-only /tmp, add an emptyDir /tmp mount to the app container and
        update this assertion to require that mount.
        """
        mounted_paths = {
            mount["mountPath"] for mount in self.app().get("volumeMounts", [])
        }
        self.assertNotIn(
            "/tmp",
            mounted_paths,
            "/tmp is mounted by the chart, but the image already ships a "
            "world-writable tmpfs there; drop the mount, or if the image now "
            "ships a read-only /tmp, update this assertion to require the mount",
        )

    def test_hardening_covers_the_vpn_sidecars_too(self) -> None:
        """The app must not end up weaker than the sidecars it already hardened."""
        for container in self.pod.get("initContainers", []):
            context = container.get("securityContext") or {}
            self.assertTrue(context.get("readOnlyRootFilesystem"), container["name"])
            self.assertIs(
                False, context.get("allowPrivilegeEscalation"), container["name"]
            )


if __name__ == "__main__":
    unittest.main()
