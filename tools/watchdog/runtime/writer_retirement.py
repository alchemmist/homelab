"""Read-only preflight inside an externally fenced NL handoff; never grants ownership."""

import uuid


def require_retired(uid, api_pods, cri_containers):
    if str(uuid.UUID(uid)) != uid:
        raise ValueError("Invalid retired Pod UID")
    if api_pods["kind"] != "PodList" or not isinstance(api_pods["items"], list):
        raise ValueError("Missing Pod inventory")
    if api_pods.get("metadata", {}).get("continue"):
        raise ValueError("Incomplete Pod inventory")
    if not isinstance(cri_containers["containers"], list):
        raise ValueError("Missing running CRI inventory")
    for pod in api_pods["items"]:
        if pod["metadata"]["uid"] == uid:
            raise RuntimeError("Previously admitted Pod still exists")
    for c in cri_containers["containers"]:
        if c["labels"]["io.kubernetes.pod.uid"] == uid:
            raise RuntimeError("Retired Pod still has a running container")


def verify_window(uid, sample, require_stale_denied, require_idle, require_same_lock):
    """Bracket the inode scan with independently sampled API/CRI and admission evidence.

    Callbacks must raise on ambiguous evidence. Neither a free flock nor two
    snapshots substitute for persistent admission and exec-time lifetime locking.
    """
    for after in (False, True):
        require_same_lock()
        require_retired(uid, *sample())
        require_stale_denied()
        if not after:
            require_idle()


def local_inventory(kubeconfig, cri_config):
    """Read all API Pods and this node's running containers without a shell or cache."""
    import json
    import subprocess

    def read(args):
        proc = subprocess.run(
            ["/usr/local/bin/k3s", *args],
            capture_output=True,
            timeout=8,
            check=False,
        )
        if proc.returncode:
            raise RuntimeError("Cannot establish current NL writer inventory")
        return json.loads(proc.stdout)

    return read(
        [
            "kubectl",
            "--kubeconfig=" + kubeconfig,
            "--request-timeout=5s",
            "get",
            "--raw",
            "/api/v1/pods",
        ]
    ), read(["crictl", "--config=" + cri_config, "ps", "-o", "json"])
