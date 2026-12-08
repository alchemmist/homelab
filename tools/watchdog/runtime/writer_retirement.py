#!/usr/bin/env python3
"""Read-only preflight inside an externally fenced NL handoff; never grants ownership."""

import uuid
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable


def require_retired(
    uid: str, api_pods: "dict[str, object]", cri_containers: "dict[str, object]"
) -> None:
    """Require the Pod UID to be retired everywhere the cluster can still expose it."""
    if str(uuid.UUID(uid)) != uid:
        message = "Invalid retired Pod UID"
        raise ValueError(message)
    if api_pods["kind"] != "PodList" or not isinstance(api_pods["items"], list):
        message = "Missing Pod inventory"
        raise ValueError(message)
    api_metadata = cast("dict[str, object]", api_pods.get("metadata", {}))
    if api_metadata.get("continue"):
        message = "Incomplete Pod inventory"
        raise ValueError(message)
    if not isinstance(cri_containers["containers"], list):
        message = "Missing running CRI inventory"
        raise ValueError(message)
    for pod in cast("list[dict[str, object]]", api_pods["items"]):
        if cast("str", cast("dict[str, object]", pod["metadata"])["uid"]) == uid:
            failure = "Previously admitted Pod still exists"
            raise RuntimeError(failure)
    for container in cast("list[dict[str, object]]", cri_containers["containers"]):
        labels = cast("dict[str, object]", container["labels"])
        if cast("str", labels["io.kubernetes.pod.uid"]) == uid:
            failure = "Retired Pod still has a running container"
            raise RuntimeError(failure)


def verify_window(
    uid: str,
    sample: "Callable[[], tuple[dict[str, object], dict[str, object]]]",
    require_stale_denied: "Callable[[], object]",
    require_idle: "Callable[[], object]",
    require_same_lock: "Callable[[], object]",
) -> None:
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
