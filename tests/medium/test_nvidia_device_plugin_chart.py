"""Offline render contract for the GPU device-plugin chart."""

import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class NvidiaDevicePluginChartTests(unittest.TestCase):
    """Verify the DaemonSet retains its real kubelet registration contract."""

    def test_render_preserves_registration_and_gpu_runtime(self) -> None:
        import yaml

        result = subprocess.run(
            [
                "helm",
                "template",
                "nvidia-device-plugin",
                "charts/nvidia-device-plugin",
                "--namespace",
                "kube-system",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.returncode == 0, result.stderr
        [daemonset] = [doc for doc in yaml.safe_load_all(result.stdout) if doc is not None]
        assert daemonset["kind"] == "DaemonSet"
        assert daemonset["metadata"]["namespace"] == "kube-system"
        pod_spec = daemonset["spec"]["template"]["spec"]
        assert pod_spec["runtimeClassName"] == "nvidia"
        assert not pod_spec["automountServiceAccountToken"]
        [container] = pod_spec["containers"]
        """Pin the cached v0.20.2 OCI index, not its amd64 config."""
        assert (
            container["image"] == "nvcr.io/nvidia/k8s-device-plugin@sha256:"
            "7673383d44a84bece724d9ca8feeadf4eee69cd46475fdff614cbbca6732d463"
        )
        [mount] = container["volumeMounts"]
        assert mount["mountPath"] == "/var/lib/kubelet/device-plugins"
        assert not mount.get("readOnly", False)
        [volume] = pod_spec["volumes"]
        assert volume["hostPath"] == {
            "path": "/var/lib/kubelet/device-plugins",
            "type": "Directory",
        }


if __name__ == "__main__":
    unittest.main()
