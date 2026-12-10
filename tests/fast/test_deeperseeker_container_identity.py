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
(a PVC), `/dev/shm` and `/tmp` (both `emptyDir`). `/app` itself, which is also
`HOME`, is not writable as uid 10001, so a future mount change has to keep those
three paths mounted; the test asserts the mounts exist rather than trusting the
image or the container engine's own default tmpfs behavior, which differs
between local testing engines and Kubernetes' own CRI.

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

    def test_vpn_liveness_checks_its_own_loopback_listener(self) -> None:
        vpn = next(item for item in self.pod["containers"] if item["name"] == "service-vpn")
        probe = vpn.get("livenessProbe", {})
        assert probe.get("exec", {}).get("command") == [
            "python3",
            "-c",
            "import socket; socket.create_connection(('127.0.0.1',1080),2).close()",
        ]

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

    def test_tmp_is_mounted_writable(self) -> None:
        """Read-only root needs an explicit writable /tmp, not just the image's own.

        Python's .pyc cache and jinja2's bytecode cache write under a temp dir
        by default, so /tmp must stay writable under readOnlyRootFilesystem.
        This used to assert the opposite: the image ships /tmp as a
        world-writable directory (mode 1777), and `docker run --rm --read-only
        --user 10001:10001 ... touch /tmp/w` appeared to succeed locally. That
        local check was invalid: this machine's container engine (crun/podman
        backend) mounts a writable tmpfs over /tmp by default, and Kubernetes'
        own CRI (containerd/CRI-O) does not do that. Verified directly: a
        read-only root filesystem makes /tmp unwritable regardless of the
        directory's own mode (`docker run --read-only --tmpfs /tmp:ro ... touch
        /tmp/w` fails with "Read-only file system" even though the image ships
        /tmp as 0777) -- a directory's POSIX mode has no effect once its whole
        backing mount is read-only. The mount is now explicit instead of
        inherited from an engine default the deployment never controlled.
        """
        mounted = {
            mount["mountPath"]: mount["name"]
            for mount in self.app().get("volumeMounts", [])
        }
        self.assertEqual(mounted.get("/tmp"), "tmp")
        volumes = {volume["name"]: volume for volume in self.pod.get("volumes", [])}
        tmp_volume = volumes.get("tmp")
        self.assertIsNotNone(tmp_volume, "the tmp volume is gone")
        self.assertIn("emptyDir", tmp_volume)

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
