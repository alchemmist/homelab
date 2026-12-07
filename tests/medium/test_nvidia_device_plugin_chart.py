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
        """Assert the rendered DaemonSet pins the exact plugin image identity.

        v0.20.2 is the owner-published, cluster-verified plugin tag
        (main 20721c33). nvcr.io rejects anonymous manifest reads, so
        the OCI digest stays owner-supplied evidence; the exact
        identity is asserted so no latest/unqualified drift slips in
        instead.
        """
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
        )
        assert result.returncode == 0, result.stderr
        [daemonset] = [doc for doc in yaml.safe_load_all(result.stdout) if doc is not None]
        assert daemonset["kind"] == "DaemonSet"
        assert daemonset["metadata"]["namespace"] == "kube-system"
        pod_spec = daemonset["spec"]["template"]["spec"]
        assert pod_spec["runtimeClassName"] == "nvidia"
        assert not pod_spec["automountServiceAccountToken"]
        [container] = pod_spec["containers"]
        assert container["image"] == "nvcr.io/nvidia/k8s-device-plugin:v0.20.2"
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
