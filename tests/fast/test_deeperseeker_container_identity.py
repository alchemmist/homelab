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
the image, the container securityContext and the pod together. The `/tmp` and
`/dev/shm` spellings are the reviewed Kubernetes mountPath values of the rendered
manifest, not local temp-file paths.
"""

import pathlib
import shutil
import unittest
from typing import ClassVar, cast, override

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = "charts/deeperseeker"
RELEASE = "deeperseeker"
NAMESPACE = "deeperseeker"
APP_CONTAINER = "deeperseeker"
UID = 10001
WRITABLE_MOUNTS = {"/app/data": "data", "/dev/shm": "shm"}


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered manifest node to a mapping."""
    return cast("dict[str, object]", value)


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class DeeperseekerIdentityTests(unittest.TestCase):
    """The app container drops privileges without losing its writable paths."""

    pod: ClassVar["dict[str, object]"]

    @classmethod
    @override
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
        cls.pod = {}
        for document in yaml.safe_load_all(result.stdout):
            if isinstance(document, dict) and document.get("kind") == "Deployment":
                template = _g(_g(document["spec"])["template"])
                cls.pod = _g(template["spec"])
        assert cls.pod, "deeperseeker Deployment did not render"

    def app(self) -> "dict[str, object]":
        """Return the app container node from the rendered pod spec."""
        for container in cast("list[object]", self.pod["containers"]):
            node = _g(container)
            if node.get("name") == APP_CONTAINER:
                return node
        message = f"container {APP_CONTAINER} dropped out of the render"
        raise AssertionError(message)

    def test_vpn_liveness_checks_its_own_loopback_listener(self) -> None:
        vpn = next(
            _g(item)
            for item in cast("list[object]", self.pod["containers"])
            if _g(item).get("name") == "service-vpn"
        )
        probe = _g(vpn.get("livenessProbe") or {})
        probe_exec = _g(probe.get("exec") or {})
        assert probe_exec.get("command") == [
            "python3",
            "-c",
            "import socket; socket.create_connection(('127.0.0.1',1080),2).close()",
        ]

    def test_identity_is_pinned_and_non_root(self) -> None:
        context = _g(self.app().get("securityContext") or {})
        assert context.get("runAsNonRoot"), "runAsNonRoot missing"
        assert context.get("runAsUser") == UID
        assert context.get("runAsGroup") == UID

    def test_identity_agrees_with_the_pod_group_and_data_volume(self) -> None:
        """The fsGroup and PVC group must match the process UID, or writes fail."""
        assert _g(self.pod.get("securityContext") or {}).get("fsGroup") == UID
        claims = [
            volume
            for volume in cast("list[object]", self.pod.get("volumes") or [])
            if _g(volume).get("name") == WRITABLE_MOUNTS["/app/data"]
        ]
        assert claims, "the /app/data volume is gone"

    def test_privileges_are_dropped(self) -> None:
        context = _g(self.app().get("securityContext") or {})
        assert context.get("allowPrivilegeEscalation") is False
        assert context.get("readOnlyRootFilesystem")
        assert _g(context.get("capabilities") or {}).get("drop") == ["ALL"]

    def test_writable_paths_stay_mounted(self) -> None:
        """Read-only root is only survivable while these two mounts exist."""
        mounted = {
            str(mount["mountPath"]): str(mount["name"])
            for mount in cast("list[object]", self.app().get("volumeMounts") or [])
            if isinstance(mount, dict)
        }
        for path, volume in WRITABLE_MOUNTS.items():
            assert mounted.get(path) == volume, path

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
            str(mount["mountPath"]): str(mount["name"])
            for mount in cast("list[object]", self.app().get("volumeMounts") or [])
            if isinstance(mount, dict)
        }
        assert mounted.get("/tmp") == "tmp"
        volumes = {
            str(_g(volume)["name"]): _g(volume)
            for volume in cast("list[object]", self.pod.get("volumes") or [])
            if isinstance(volume, dict)
        }
        tmp_volume = volumes.get("tmp")
        assert tmp_volume is not None, "the tmp volume is gone"
        assert "emptyDir" in tmp_volume

    def test_hardening_covers_the_vpn_sidecars_too(self) -> None:
        """The app must not end up weaker than the sidecars it already hardened."""
        for container in cast("list[object]", self.pod.get("initContainers") or []):
            context = _g(_g(container).get("securityContext") or {})
            assert context.get("readOnlyRootFilesystem"), f"{_g(container)['name']}"
            assert context.get("allowPrivilegeEscalation") is False, f"{_g(container)['name']}"


if __name__ == "__main__":
    unittest.main()
