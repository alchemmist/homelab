"""Checkpointed binary graph evidence. PNG bytes stay on the existing private PVC.

Only small, content-addressed references enter job JSON. No base64 or image bytes
are sent to the model or stored in its context. Existing S3 publication performs
its ordinary immutable PUT/GET verification on the reconstructed exact bytes.
The screenshot spool is bounded: it must not exhaust the queue PVC, and
checkpointed historical files are never deleted to make room for a new
screenshot.
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from services.spi.backend.evidence_bundle import grafana_panel_url
    from services.spi.backend.graph_contract import (
        GraphError,
        canonical,
        parse_annotation,
        resolve,
        validate_png,
    )
else:
    from evidence_bundle import grafana_panel_url
    from graph_contract import GraphError, canonical, parse_annotation, resolve, validate_png

if TYPE_CHECKING:
    from collections.abc import Sequence

    from graph_client import GraphClient

ARTIFACT_ROOT = Path("/data/graphs")
MIN_FREE_BYTES = 256 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")


def _private_fd(fd: int, *, directory: bool) -> os.stat_result:
    """Tighten only service-owned, service-group, non-world-accessible objects.

    Kubelet fsGroup can add group permissions on a previously private
    PVC, so ownership and mode are asserted here. Never follow links,
    chown foreign data, accept world access, or relax checks.
    """
    info = os.fstat(fd)
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not expected or info.st_uid != os.getuid() or info.st_mode & 0o007:
        msg = "GRAPH_CHECKPOINT_INVALID"
        raise GraphError(msg)
    if info.st_mode & 0o077:
        if info.st_gid != os.getegid():
            msg = "GRAPH_CHECKPOINT_INVALID"
            raise GraphError(msg)
        os.fchmod(fd, 0o700 if directory else 0o600)
    info = os.fstat(fd)
    if info.st_mode & 0o077:
        msg = "GRAPH_CHECKPOINT_INVALID"
        raise GraphError(msg)
    return info


def _directory(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        msg = "GRAPH_CHECKPOINT_INVALID"
        raise GraphError(msg) from None
    try:
        _private_fd(fd, directory=True)
    finally:
        os.close(fd)
    return path


def _read(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = _private_fd(stream.fileno(), directory=False)
        if info.st_size > limit:
            msg = "GRAPH_CHECKPOINT_INVALID"
            raise GraphError(msg)
        result = stream.read(limit + 1)
    if len(result) > limit:
        msg = "GRAPH_CHECKPOINT_INVALID"
        raise GraphError(msg)
    return result


def _immutable(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".capture-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                if _read(path, len(data)) != data:
                    msg = "GRAPH_CHECKPOINT_CONFLICT"
                    raise GraphError(msg) from None
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)


def read_artifact(ref: object) -> bytes:
    """Return the exact checkpointed PNG bytes for one two-field reference."""
    if (
        not isinstance(ref, dict)
        or set(ref) != {"event_key", "render_digest"}
        or any(not isinstance(v, str) or not HEX.fullmatch(v) for v in ref.values())
    ):
        msg = "GRAPH_CHECKPOINT_INVALID"
        raise GraphError(msg)
    directory = _directory(_directory(ARTIFACT_ROOT) / cast("str", ref["event_key"]))
    data = _read(directory / (cast("str", ref["render_digest"]) + ".png"), 2 * 1024 * 1024)
    validate_png(data)
    return data


def _capture_png(
    path: Path, request: dict[str, object], client: GraphClient, remaining: float
) -> tuple[bytes, dict[str, object]]:
    """Reuse a verified checkpoint or persist a newly rendered PNG within the spool budget."""
    if path.exists():
        data = _read(path, 2 * 1024 * 1024)
        return data, validate_png(data)
    if remaining <= 0:
        msg = "GRAPH_CAPTURE_DEFERRED"
        raise GraphError(msg)
    data, meta = client.render(request, seconds=remaining)
    validate_png(data)
    used = sum(p.stat().st_size for p in ARTIFACT_ROOT.glob("*/*.png") if not p.is_symlink())
    if used + len(data) > 512 * 1024 * 1024:
        msg = "GRAPH_STORAGE_BUDGET"
        raise GraphError(msg)
    filesystem = os.statvfs(path.parent)
    if filesystem.f_bavail * filesystem.f_frsize < len(data) + MIN_FREE_BYTES:
        msg = "GRAPH_STORAGE_BUDGET"
        raise GraphError(msg)
    _immutable(path, data)
    return data, meta


def _observation_time(directory: Path, specs: list[dict[str, object]]) -> str:
    """Reuse the immutable observation time only for the exact saved graph request."""
    capture = directory / "capture.json"
    if capture.exists():
        state = json.loads(_read(capture, 65536))
        if not isinstance(state, dict) or state.get("specs") != specs:
            msg = "GRAPH_CHECKPOINT_CONFLICT"
            raise GraphError(msg)
        observed = state.get("observed_at")
        if not isinstance(observed, str):
            msg = "GRAPH_CHECKPOINT_INVALID"
            raise GraphError(msg)
    else:
        observed = datetime.datetime.now(datetime.UTC).isoformat()
        _immutable(capture, canonical({"specs": specs, "observed_at": observed}).encode("ascii"))
    return observed


def collect(
    event: dict[str, object],
    client: GraphClient,
    *,
    deadline: float | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Capture the annotation's graphs once per incident into private checkpoints.

    The walk is one linear pipeline over the parsed specs; each refusal has a
    stable code, and the storage-budget raises stay inside the loop's guarded
    try so the surrounding except folds them into a missing-gap receipt
    instead of aborting the whole snapshot.
    """
    annotations = event.get("annotations", {})
    if not isinstance(annotations, dict):
        raise GraphError
    specs = parse_annotation(annotations.get("spi_graphs"))
    if not specs:
        return [], []
    event_key = event.get("event_key")
    if not isinstance(event_key, str) or not HEX.fullmatch(event_key):
        msg = "GRAPH_CHECKPOINT_INVALID"
        raise GraphError(msg)
    directory = _directory(_directory(ARTIFACT_ROOT) / event_key)
    observed = _observation_time(directory, specs)
    artifacts: list[dict[str, object]] = []
    missing: list[dict[str, object]] = []
    for spec in specs:
        request = None
        try:
            remaining = 20 if deadline is None else min(20, deadline - time.monotonic())
            request = resolve(
                spec,
                event["labels"],
                starts_at=event["startsAt"],
                observed_at=observed,
                ends_at=event.get("endsAt"),
                status=event["status"],
                purpose="spi",
            )
            path = directory / (cast("str", request["digest"]) + ".png")
            data, meta = _capture_png(path, request, client, remaining)
            source = {
                "kind": "grafana_panel_png",
                "graph_id": spec["id"],
                "title": spec["title"],
                "dashboard_uid": spec["dashboard_uid"],
                "panel_id": spec["panel_id"],
                "variables": request["variables"],
                "from_ms": request["from_ms"],
                "to_ms": request["to_ms"],
                "observed_at": observed,
                "collected_at": datetime.datetime.fromtimestamp(
                    path.stat().st_mtime, datetime.UTC
                ).isoformat(),
                "mode": request["mode"],
                "render_digest": request["digest"],
            }
            artifacts.append(
                {
                    "name": "graph-" + cast("str", spec["id"]) + ".png",
                    "source": source,
                    "sha256": meta["sha256"],
                    "stored_bytes": len(data),
                    "reference": {"event_key": event_key, "render_digest": request["digest"]},
                }
            )
        except (GraphError, OSError, ValueError, KeyError) as exc:
            if isinstance(exc, GraphError) and exc.code == "GRAPH_CAPTURE_DEFERRED":
                raise
            gap: dict[str, object] = {
                "source": "graph:" + cast("str", spec["id"]),
                "reason": exc.code if isinstance(exc, GraphError) else "GRAPH_CAPTURE_FAILED",
            }
            if request:
                panel = {
                    key: request[key]
                    for key in ("dashboard_uid", "panel_id", "variables", "from_ms", "to_ms")
                }
                panel["title"] = spec["title"]
                gap["panel"] = panel
            missing.append(gap)
    return artifacts, missing


def attach(
    bundle: dict[str, object],
    artifacts: list[dict[str, object]],
    missing: Sequence[dict[str, object]] = (),
) -> dict[str, object]:
    """Upgrade storage manifest only. Text/model context and legacy parts remain intact.

    Deepcopy preserves internal aliases, so the model's index is
    detached deliberately before mutation.
    """
    if not artifacts and not missing:
        return bundle
    bundle = copy.deepcopy(bundle)
    bundle["model_context"] = copy.deepcopy(bundle["model_context"])
    manifest = cast("dict[str, object]", bundle["manifest"])
    manifest_missing = cast("list[object]", manifest["missing"])
    manifest_missing += list(missing)
    for gap in missing:
        if gap.get("panel"):
            panel = cast("dict[str, object]", gap["panel"])
            manifest_links = cast("list[object]", manifest["links"])
            manifest_links.append(
                {
                    "title": cast("str", panel["title"]) + " (capture unavailable)",
                    "url": grafana_panel_url(panel),
                }
            )
    if not artifacts:
        return bundle
    manifest["format"] = "socrat-evidence-v3"
    manifest_artifacts = cast("list[dict[str, object]]", manifest["artifacts"])
    for row in manifest_artifacts:
        row["stored_bytes"] = row["stored_chars"]
    refs: dict[str, object] = {}
    for item in artifacts:
        aid = "E" + str(len(manifest_artifacts) + 1).zfill(3)
        raw = read_artifact(item["reference"])
        if len(raw) != item["stored_bytes"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
            msg = "GRAPH_CHECKPOINT_INVALID"
            raise GraphError(msg)
        manifest_artifacts.append(
            {
                "id": aid,
                "name": item["name"],
                "source": item["source"],
                "sha256": item["sha256"],
                "stored_bytes": len(raw),
                "mime_type": "image/png",
                "truncated": False,
                "redaction_applied": False,
                "redaction_note": (
                    "Grafana PNG is not text-redacted; same private evidence authorization applies."
                ),
            }
        )
        refs[aid] = item["reference"]
    bundle["binary_refs"] = refs
    return bundle
