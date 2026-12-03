#!/usr/bin/env python
"""Reconcile Grafana Git Sync repositories with manifests collected by k8s-sidecar.

k8s-sidecar writes every key of the labelled Secrets/ConfigMaps into FOLDER and
runs this script after each change. The script applies every
provisioning.grafana.app/v0alpha1 Repository found there through the Grafana API
and deletes repositories it created earlier whose manifest is gone.
Repositories without the managed-by label (e.g. created in the UI) are never
touched.
"""

import base64
import collections.abc
import fcntl
import hashlib
import json
import os
import ssl
import subprocess
import sys
import time
import typing
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

API_GROUP_VERSION = "provisioning.grafana.app/v0alpha1"
KIND = "Repository"
MANAGED_LABEL = "app.kubernetes.io/managed-by"
MANAGED_VALUE = "grafana-repository-sidecar"
SPEC_CHECKSUM = "grafana-repository-sidecar/spec-checksum"
SECURE_CHECKSUM = "grafana-repository-sidecar/secure-checksum"
HEALTHY_STATUS = 200
NOT_FOUND_STATUS = 404

FOLDER = os.environ.get("FOLDER", "/tmp/repositories")
API_URL = os.environ.get("REPOSITORY_SYNC_API_URL", "http://localhost:3000").rstrip("/")
API_NAMESPACE = os.environ.get("REPOSITORY_SYNC_NAMESPACE", "default")
API_TIMEOUT = int(os.environ.get("REPOSITORY_SYNC_TIMEOUT", "300"))
SKIP_TLS_VERIFY = os.environ.get("REPOSITORY_SYNC_SKIP_TLS_VERIFY", "false").lower() == "true"
HEALTH_PORT = os.environ.get("HEALTH_PORT", "8080")
USERNAME = os.environ.get("REQ_USERNAME", "")
PASSWORD = os.environ.get("REQ_PASSWORD", "")

COLLECTION = f"{API_URL}/apis/{API_GROUP_VERSION}/namespaces/{API_NAMESPACE}/repositories"
DEFERRED_MARKER = str(Path(FOLDER) / ".repository-sync.deferred")
LOCK_FILE = str(Path(FOLDER) / ".repository-sync.lock")


def _log_stream() -> typing.IO[str]:
    """Return the writable stream the sync log is printed to."""
    # k8s-sidecar captures the script output and only prints it with LOG_LEVEL=DEBUG.
    # Write to the stdout of the sidecar process instead, so the sync shows up in the
    # container logs.
    try:
        return Path("/proc/1/fd/1").open("a", buffering=1)
    except OSError:
        return sys.stderr


LOG = _log_stream()


def log(level: str, msg: str) -> None:
    """Append one timestamped line to the sidecar's stdout."""
    print(
        f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {level} repository-sync: {msg}",
        file=LOG,
        flush=True,
    )


class ApiError(Exception):
    """A Grafana API call that answered with an HTTP error status."""

    def __init__(self, status: int, body: str) -> None:
        """Memorize the HTTP status and the decoded error body."""
        super().__init__(f"HTTP {status}: {body}")
        self.status = status


def api(method: str, url: str, body: object | None = None) -> dict[str, object]:
    """Call the Grafana API and return the decoded JSON answer."""
    headers = {"Accept": "application/json"}
    if USERNAME or PASSWORD:
        credentials = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
        headers["Authorization"] = f"Basic {credentials}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    context: ssl.SSLContext | None = None
    if SKIP_TLS_VERIFY:
        # ssl._create_unverified_context() with its defaults is exactly this context;
        # spelled out so the linters see what the skip switch does.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(request, timeout=30, context=context) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="replace").strip()) from None
    return json.loads(raw) if raw else {}


def sidecar_ready() -> bool:
    """Report whether k8s-sidecar finished its initial list of all resources."""
    # k8s-sidecar answers 503 "NOT READY" on /healthz until its initial list of all
    # resources is done.
    try:
        with urllib.request.urlopen(
            f"http://localhost:{HEALTH_PORT}/healthz",
            timeout=5,
        ) as response:
            return bool(response.status == HEALTHY_STATUS)
    except urllib.error.HTTPError as e:
        return "NOT READY" not in e.read().decode(errors="replace")
    except OSError:
        # No health server to ask, do not wait for it.
        return True


def grafana_ready() -> bool:
    """Probe the Grafana API collection once."""
    api("GET", COLLECTION + "?limit=1")
    return True


def wait_for(
    check: collections.abc.Callable[[], bool],
    what: str,
    timeout: int | None = API_TIMEOUT,
) -> None:
    """Poll check() until it passes or the timeout budget is spent."""
    deadline = None if timeout is None else time.monotonic() + timeout
    delay = 1
    while True:
        try:
            if check():
                return
            reason = "not ready"
        except (ApiError, OSError) as e:
            reason = str(e)
        if deadline is not None and time.monotonic() >= deadline:
            msg = f"{what} not available after {timeout}s: {reason}"
            raise TimeoutError(msg)
        log("INFO", f"waiting for {what} ({reason}), retrying in {delay}s")
        time.sleep(delay)
        delay = min(delay * 2, 30)


def checksum(value: object) -> str:
    """Return a stable checksum of any JSON-shaped value."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def load_manifests() -> tuple[dict[str, dict[str, object]], bool]:
    """Return ({name: manifest}, complete). complete is False if anything could not be used."""
    manifests: dict[str, dict[str, object]] = {}
    complete = True
    for filename in sorted(p.name for p in Path(FOLDER).iterdir()):
        path = Path(FOLDER) / filename
        if filename.startswith(".") or not path.is_file():
            continue
        try:
            with path.open() as f:
                docs = [doc for doc in yaml.safe_load_all(f) if doc is not None]
        except (OSError, yaml.YAMLError) as e:
            log("ERROR", f"{filename}: cannot parse file: {' '.join(str(e).split())}")
            complete = False
            continue
        for doc in docs:
            if (
                not isinstance(doc, dict)
                or doc.get("apiVersion") != API_GROUP_VERSION
                or doc.get("kind") != KIND
            ):
                log(
                    "ERROR",
                    f"{filename}: skipping document, expected apiVersion"
                    f" {API_GROUP_VERSION} and kind {KIND}",
                )
                complete = False
                continue
            name = (doc.get("metadata") or {}).get("name")
            if not name:
                log("ERROR", f"{filename}: skipping {KIND} without metadata.name")
                complete = False
                continue
            if name in manifests:
                log("ERROR", f"{filename}: duplicate {KIND} {name}, keeping the first one")
                complete = False
                continue
            manifests[name] = doc
    return manifests, complete


def desired_object(
    name: str,
    manifest: collections.abc.Mapping[str, object],
    existing: collections.abc.Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build the Repository object the manifest maps to."""
    metadata = typing.cast("dict[str, object]", manifest.get("metadata") or {})
    labels = dict(typing.cast("dict[str, object]", metadata.get("labels") or {}))
    labels[MANAGED_LABEL] = MANAGED_VALUE
    annotations = dict(typing.cast("dict[str, object]", metadata.get("annotations") or {}))
    annotations[SPEC_CHECKSUM] = checksum(
        [manifest.get("spec"), metadata.get("labels"), metadata.get("annotations")],
    )
    annotations[SECURE_CHECKSUM] = checksum(manifest.get("secure"))
    obj: dict[str, object] = {
        "apiVersion": API_GROUP_VERSION,
        "kind": KIND,
        "metadata": {
            "name": name,
            "namespace": API_NAMESPACE,
            "labels": labels,
            "annotations": annotations,
        },
        "spec": manifest.get("spec") or {},
    }
    if existing is not None:
        typing.cast(
            "dict[str, object]",
            obj["metadata"],
        )["resourceVersion"] = typing.cast(
            "dict[str, object]",
            existing["metadata"],
        )["resourceVersion"]
    stored_secure_checksum = typing.cast(
        "dict[str, object]",
        typing.cast(
            "dict[str, object]",
            (existing or {}).get("metadata", {}),
        ).get("annotations", {}),
    ).get(SECURE_CHECKSUM)
    if manifest.get("secure") and stored_secure_checksum != annotations[SECURE_CHECKSUM]:
        # Grafana stores a new secure value every time secure.*.create is sent and keeps
        # the stored values if secure is omitted, so only send it when it changed.
        obj["secure"] = manifest["secure"]
    return obj


def apply(name: str, manifest: collections.abc.Mapping[str, object]) -> None:
    """Create or update the repository the named manifest describes."""
    url = f"{COLLECTION}/{name}"
    try:
        existing = api("GET", url)
    except ApiError as e:
        if e.status != NOT_FOUND_STATUS:
            raise
        api("POST", COLLECTION, desired_object(name, manifest))
        log("INFO", f"created repository {name}")
        return

    existing_metadata = typing.cast("dict[str, object]", existing.get("metadata", {}))
    managed = (
        typing.cast("dict[str, object]", existing_metadata.get("labels", {})).get(MANAGED_LABEL)
        == MANAGED_VALUE
    )
    if not managed:
        log(
            "WARN",
            f"repository {name} already exists and was not created by this sidecar, taking it over",
        )
    want = desired_object(name, manifest, existing)
    have_annotations = typing.cast(
        "dict[str, object]",
        existing_metadata.get("annotations", {}),
    )
    if managed and all(
        have_annotations.get(k)
        == typing.cast(
            "dict[str, object]",
            typing.cast("dict[str, object]", want["metadata"])["annotations"],
        )[k]
        for k in (SPEC_CHECKSUM, SECURE_CHECKSUM)
    ):
        return
    api("PUT", url, want)
    log(
        "INFO",
        f"updated repository {name}" + (" including secure values" if "secure" in want else ""),
    )


def prune(manifests: collections.abc.Mapping[str, object]) -> int:
    """Delete managed repositories whose manifests are gone; return the failure count."""
    errors = 0
    selector = urllib.parse.quote(f"{MANAGED_LABEL}={MANAGED_VALUE}")
    items = typing.cast(
        "list[dict[str, object]]",
        api("GET", f"{COLLECTION}?labelSelector={selector}").get("items", []),
    )
    for item in items:
        metadata = typing.cast("dict[str, object]", item.get("metadata", {}))
        name = metadata.get("name")
        if (
            typing.cast("dict[str, object]", metadata.get("labels", {})).get(MANAGED_LABEL)
            != MANAGED_VALUE
            or name in manifests
        ):
            continue
        if metadata.get("deletionTimestamp"):
            continue
        try:
            api("DELETE", f"{COLLECTION}/{name}")
            log("INFO", f"deleted repository {name}, its manifest is gone")
        except ApiError as e:
            log("ERROR", f"deleting repository {name} failed: {e}")
            errors += 1
    return errors


def sync(timeout: int | None) -> int:
    """Apply every manifest, then prune; return the failure count."""
    wait_for(grafana_ready, f"Grafana API at {API_URL}", timeout)
    manifests, complete = load_manifests()
    errors = 0 if complete else 1
    for name, manifest in manifests.items():
        try:
            apply(name, manifest)
        except ApiError as e:
            log("ERROR", f"applying repository {name} failed: {e}")
            errors += 1
    if complete:
        errors += prune(manifests)
    else:
        log("WARN", "not deleting any repositories because some manifests could not be read")
    return errors


def locked_sync(timeout: int | None = API_TIMEOUT) -> int:
    """Run sync() under the lock file; return the process exit code."""
    try:
        with Path(LOCK_FILE).open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            errors = sync(timeout)
    except Exception as e:  # pylint: disable=broad-except
        log("ERROR", f"sync failed: {e}")
        return 1
    log(
        "INFO" if errors == 0 else "ERROR",
        f"sync of {API_NAMESPACE} finished with {errors} error(s)",
    )
    return 1 if errors else 0


def deferred_sync() -> int:
    """Run the deferred sync after the initial sidecar list; return the exit code."""
    try:
        wait_for(sidecar_ready, "initial sidecar sync")
    except TimeoutError as e:
        log("ERROR", str(e))
        return 1
    finally:
        Path(DEFERRED_MARKER).unlink()
    # Nothing triggers another run after the initial sync, so wait as long as Grafana
    # needs to start.
    return locked_sync(timeout=None)


def main() -> int:
    """Run one sync; return the process exit code."""
    if sys.argv[1:] == ["--deferred"]:
        return deferred_sync()

    if not sidecar_ready():
        # The sidecar runs the script after each resource type and namespace of its initial list.
        # Syncing now could delete repositories whose manifests just are not written yet, so sync
        # once in the background when the initial list is done. This also keeps the sidecar from
        # blocking while Grafana is still starting.
        log("INFO", "initial sidecar sync in progress, syncing repositories once it is done")
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--deferred"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return 0

    return locked_sync()


if __name__ == "__main__":
    sys.exit(main())
