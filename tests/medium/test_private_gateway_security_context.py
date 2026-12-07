"""Rendered private-gateway pod runs as nginx's unprivileged account.

The gateway is the per-node private HTTPS ingress. It historically ran as root
with no securityContext, which made it the run-as-non-root / read-only-root-fs
residual in the syncthing namespace. This test pins the rendered identity so it
cannot silently regress back to root.

The runtime shape it asserts is proven out-of-band (container runtime test):
non-root + a read-only root filesystem only work because the nginx pid file and
request buffers are relocated into a writable emptyDir. The assertions therefore
span BOTH the DaemonSet and the generated per-node nginx config: the emptyDir
mount path must equal every relocated path in the config, or nginx fails to
start with "mkdir() ... Read-only file system".
"""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "private-gateway"
# The nginx account baked into nginx:alpine (USER-less image, `user nginx;`).
NGINX_UID = 101
NGINX_GID = 101
WRITABLE_DIR = "/var/run/nginx"


def _rendered() -> list[dict[str, object]]:
    text = subprocess.check_output(
        ["helm", "template", "private-gateway", str(CHART), "--namespace", "syncthing"],
        text=True,
    )
    return [item for item in yaml.safe_load_all(text) if isinstance(item, dict)]


def _daemon_set(docs: list[dict[str, object]]) -> dict[str, object]:
    return next(item for item in docs if item["kind"] == "DaemonSet")


def _pod(daemon_set: dict[str, object]) -> dict[str, object]:
    return daemon_set["spec"]["template"]["spec"]


def _container(pod: dict[str, object]) -> dict[str, object]:
    containers = pod["containers"]
    return next(c for c in containers if c["name"] == "private-gui")


def test_pod_is_non_root_with_read_only_root_and_dropped_capabilities() -> None:
    """The gateway must run as the nginx UID, never as root, with a hardened fs."""
    pod = _pod(_daemon_set(_rendered()))
    pod_sc = pod["securityContext"]
    assert pod_sc["runAsNonRoot"] is True
    # runAsNonRoot alone is rejected by the kubelet for a USER-less image whose
    # master still starts as root, so an explicit non-zero UID is required.
    assert pod_sc["runAsUser"] == NGINX_UID
    assert pod_sc["runAsUser"] != 0
    assert pod_sc["runAsGroup"] == NGINX_GID
    # fsGroup makes the writable emptyDir group-writable for the nginx GID.
    assert pod_sc["fsGroup"] == NGINX_GID

    container_sc = _container(pod)["securityContext"]
    assert container_sc["readOnlyRootFilesystem"] is True
    assert container_sc["allowPrivilegeEscalation"] is False
    assert "ALL" in container_sc["capabilities"]["drop"]


def test_generated_nginx_config_relocates_pid_and_temp_into_writable_dir() -> None:
    """Under a read-only root fs nginx must not use the image's /run or /var/cache."""
    docs = _rendered()
    config_map = next(item for item in docs if item["kind"] == "ConfigMap")
    node_confs = {k: v for k, v in config_map["data"].items() if k.endswith(".conf")}
    assert node_confs, "expected at least one generated per-node nginx config"

    reloc_lines = [f"{WRITABLE_DIR}/nginx.pid"]
    for directive in (
        "client_body_temp_path",
        "proxy_temp_path",
        "fastcgi_temp_path",
        "uwsgi_temp_path",
        "scgi_temp_path",
    ):
        reloc_lines.append(f"{directive} {WRITABLE_DIR}/")

    for name, conf in node_confs.items():
        lines = conf.splitlines()
        pid = [ln for ln in lines if ln.strip().startswith("pid ")]
        assert len(pid) == 1, f"{name}: expected exactly one pid directive"
        assert pid[0].strip() == f"pid {WRITABLE_DIR}/nginx.pid;", name
        for directive in (
            "client_body_temp_path",
            "proxy_temp_path",
            "fastcgi_temp_path",
            "uwsgi_temp_path",
            "scgi_temp_path",
        ):
            hits = [ln.strip() for ln in lines if directive in ln]
            assert len(hits) == 1, f"{name}: expected one {directive}"
            # Relocated, never left on the read-only image built-in.
            assert f"{WRITABLE_DIR}/" in hits[0], f"{name}: {directive} not relocated"
        assert "/var/cache/nginx" not in conf, f"{name}: still uses read-only /var/cache"


def test_writable_emptydir_is_mounted_at_the_relocation_dir() -> None:
    """The pid/temp relocation target must be a writable mount, not the root fs."""
    pod = _pod(_daemon_set(_rendered()))
    container = _container(pod)

    mount = next(m for m in container["volumeMounts"] if m["name"] == "nginx-writable")
    assert mount["mountPath"] == WRITABLE_DIR
    assert not mount.get("readOnly", False)

    volumes = {v["name"]: v for v in pod["volumes"]}
    assert "nginx-writable" in volumes, sorted(volumes)
    # emptyDir (not hostPath/PVC): created writable, sized to the ephemeral buffers.
    assert volumes["nginx-writable"].get("emptyDir") is not None, volumes["nginx-writable"]


def test_startup_runs_nginx_from_the_writable_dir_not_the_read_only_etc() -> None:
    """The container must never write to the root-owned /etc/nginx/nginx.conf.

    The image ships /etc/nginx/nginx.conf as root:root 0644. Under
    readOnlyRootFilesystem + runAsUser 101 a `cp ... /etc/nginx/nginx.conf` fails
    (Read-only file system AND Permission denied), so the pod would CrashLoop.
    Proven on nginx:1.27-alpine in a container runtime. The startup must instead
    copy the per-node config into the writable emptyDir and start nginx with
    `-c` there.
    """
    command = _container(_pod(_daemon_set(_rendered())))["command"]
    script = "\n".join(command)
    # Drop comment lines so we assert on executed statements only.
    code = "\n".join(ln for ln in script.splitlines() if not ln.strip().startswith("#"))
    # Never write to / run the built-in config: it is root-owned on the read-only
    # root fs, so any use as a cp target or `-c` argument would fail at startup.
    assert "/etc/nginx/nginx.conf" not in code, code
    # Config is staged into the writable emptyDir and nginx is launched from it.
    assert f"cp \"/etc/nginx/nodes/${{NODE_NAME}}.conf\" {WRITABLE_DIR}/nginx.conf" in code, code
    assert f"nginx -t -c {WRITABLE_DIR}/nginx.conf" in code, code
    assert f"exec nginx -c {WRITABLE_DIR}/nginx.conf -g 'daemon off;'" in code, code

