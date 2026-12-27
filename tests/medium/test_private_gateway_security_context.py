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

NGINX_UID/NGINX_GID below are the nginx account baked into nginx:alpine
(USER-less image, `user nginx;`).
"""

import subprocess
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "private-gateway"
NGINX_UID = 101
NGINX_GID = 101
WRITABLE_DIR = "/var/run/nginx"


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered manifest node to a mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one rendered manifest node to a list."""
    return cast("list[object]", value)


def _rendered() -> "list[dict[str, object]]":
    """Helm-render the gateway chart as plain document mappings."""
    text = subprocess.check_output(
        ["helm", "template", "private-gateway", str(CHART), "--namespace", "syncthing"],
        text=True,
    )
    return [item for item in yaml.safe_load_all(text) if isinstance(item, dict)]


def _daemon_set(docs: "list[dict[str, object]]") -> "dict[str, object]":
    """Pick the one DaemonSet document out of the rendered set."""
    return next(item for item in docs if item["kind"] == "DaemonSet")


def _pod(daemon_set: "dict[str, object]") -> "dict[str, object]":
    """Narrow the DaemonSet document down to its pod spec node."""
    return _g(_g(_g(daemon_set["spec"])["template"])["spec"])


def _container(pod: "dict[str, object]") -> "dict[str, object]":
    """Pick the private-gui container node out of the pod spec."""
    return _g(next(c for c in _l(pod["containers"]) if _g(c)["name"] == "private-gui"))


def test_pod_is_non_root_with_read_only_root_and_dropped_capabilities() -> None:
    """The gateway must run as the nginx UID, never as root, with a hardened fs.

    runAsNonRoot alone is rejected by the kubelet for a USER-less image whose
    master still starts as root, so an explicit non-zero UID is required, and
    fsGroup makes the writable emptyDir group-writable for the nginx GID.
    """
    pod = _pod(_daemon_set(_rendered()))
    pod_sc = _g(pod["securityContext"])
    assert pod_sc["runAsNonRoot"] is True
    assert pod_sc["runAsUser"] == NGINX_UID
    assert pod_sc["runAsUser"] != 0
    assert pod_sc["runAsGroup"] == NGINX_GID
    assert pod_sc["fsGroup"] == NGINX_GID

    container_sc = _g(_container(pod)["securityContext"])
    assert container_sc["readOnlyRootFilesystem"] is True
    assert container_sc["allowPrivilegeEscalation"] is False
    assert "ALL" in _l(_g(container_sc["capabilities"])["drop"])


def test_generated_nginx_config_relocates_pid_and_temp_into_writable_dir() -> None:
    """Under a read-only root fs nginx must not use the image's /run or /var/cache.

    Each temp directive must be relocated into the writable dir, never left on
    the read-only image built-in.
    """
    docs = _rendered()
    config_map = next(item for item in docs if item["kind"] == "ConfigMap")
    node_confs = {
        str(key): cast("str", value)
        for key, value in _g(config_map["data"]).items()
        if str(key).endswith(".conf")
    }
    assert node_confs, "expected at least one generated per-node nginx config"

    reloc_lines = [f"{WRITABLE_DIR}/nginx.pid"]
    reloc_lines.extend(
        f"{directive} {WRITABLE_DIR}/"
        for directive in (
            "client_body_temp_path",
            "proxy_temp_path",
            "fastcgi_temp_path",
            "uwsgi_temp_path",
            "scgi_temp_path",
        )
    )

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
            assert f"{WRITABLE_DIR}/" in hits[0], f"{name}: {directive} not relocated"
        assert "/var/cache/nginx" not in conf, f"{name}: still uses read-only /var/cache"


def test_writable_emptydir_is_mounted_at_the_relocation_dir() -> None:
    """The pid/temp relocation target must be a writable mount, not the root fs.

    The volume must stay an emptyDir (not hostPath/PVC): created writable,
    sized to the ephemeral buffers.
    """
    pod = _pod(_daemon_set(_rendered()))
    container = _container(pod)

    mount = _g(next(m for m in _l(container["volumeMounts"]) if _g(m)["name"] == "nginx-writable"))
    assert mount["mountPath"] == WRITABLE_DIR
    assert not mount.get("readOnly", False)

    volumes = {cast("str", _g(v)["name"]): _g(v) for v in _l(pod["volumes"])}
    assert "nginx-writable" in volumes, sorted(volumes)
    assert volumes["nginx-writable"].get("emptyDir") is not None, volumes["nginx-writable"]


def test_startup_runs_nginx_from_the_writable_dir_not_the_read_only_etc() -> None:
    """The container must never write to the root-owned /etc/nginx/nginx.conf.

    The image ships /etc/nginx/nginx.conf as root:root 0644. Under
    readOnlyRootFilesystem + runAsUser 101 a `cp ... /etc/nginx/nginx.conf` fails
    (Read-only file system AND Permission denied), so the pod would CrashLoop.
    Proven on nginx:1.27-alpine in a container runtime. The startup must instead
    copy the per-node config into the writable emptyDir and start nginx with
    `-c` there, so the assertions run against executed statements only (comment
    lines dropped) and never touch the built-in config as a cp target or a `-c`
    argument.
    """
    container = _container(_pod(_daemon_set(_rendered())))
    script = "\n".join(cast("list[str]", container["command"]))
    code = "\n".join(ln for ln in script.splitlines() if not ln.strip().startswith("#"))
    assert "/etc/nginx/nginx.conf" not in code, code
    assert f'cp "/etc/nginx/nodes/${{NODE_NAME}}.conf" {WRITABLE_DIR}/nginx.conf' in code, code
    assert f"nginx -t -c {WRITABLE_DIR}/nginx.conf" in code, code
    assert f"exec nginx -c {WRITABLE_DIR}/nginx.conf -g 'daemon off;'" in code, code
