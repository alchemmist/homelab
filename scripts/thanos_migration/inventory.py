"""Reconcile a complete Thanos block manifest against both object listings."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

BAD_BLOCK = "incomplete or inconsistent block inventory"
BLOCK_ID = r"[0-9A-HJKMNP-TV-Z]{26}"


@dataclass(frozen=True)
class BlockPlan:
    """Size-only triage, never verification evidence or authorization to write."""

    missing: tuple[str, ...]
    present: tuple[str, ...]
    missing_bytes: int


def _manifest(uid: str, meta: Mapping[str, object]) -> dict[str, int]:
    if not re.fullmatch(BLOCK_ID, uid) or meta.get("ulid") != uid:
        raise ValueError(BAD_BLOCK)
    thanos = meta.get("thanos")
    if not isinstance(thanos, dict) or not thanos:
        raise ValueError(BAD_BLOCK)
    segments, files = thanos.get("segment_files"), thanos.get("files")
    if not isinstance(segments, list) or not segments or not isinstance(files, list):
        raise ValueError(BAD_BLOCK)
    if segments != [f"{n:06d}" for n in range(1, len(segments) + 1)]:
        raise ValueError(BAD_BLOCK)
    expected = {"index", "meta.json", *(f"chunks/{segment}" for segment in segments)}
    data: dict[str, int] = {}
    for row in files:
        path = row.get("rel_path") if isinstance(row, dict) else None
        if not isinstance(path, str) or path not in expected:
            raise ValueError(BAD_BLOCK)
        expected.remove(path)
        if path != "meta.json":
            size = row.get("size_bytes")
            if type(size) is not int or size <= 0:
                raise ValueError(BAD_BLOCK)
            data[f"{uid}/{path}"] = size
    if expected:
        raise ValueError(BAD_BLOCK)
    return data


def reconcile_block(
    uid: str, meta: Mapping[str, object], source: Mapping[str, int], candidate: Mapping[str, int]
) -> BlockPlan:
    """Reject markers, published candidate metadata, extra data and size conflicts."""
    data = _manifest(uid, meta)
    prefix = f"{uid}/"
    metadata = f"{prefix}meta.json"
    src = {key for key in source if key.startswith(prefix)}
    dst = {key for key in candidate if key.startswith(prefix)}
    if src != data.keys() | {metadata} or not dst <= data.keys():
        raise ValueError(BAD_BLOCK)
    if type(source[metadata]) is not int or source[metadata] <= 0:
        raise ValueError(BAD_BLOCK)
    for listing in (source, candidate):
        if any(key.startswith(f"markers/{uid}-") for key in listing):
            raise ValueError(BAD_BLOCK)
        if any(
            type(listing[key]) is not int or listing[key] != data[key]
            for key in data.keys() & listing.keys()
        ):
            raise ValueError(BAD_BLOCK)
    missing = tuple(sorted(data.keys() - dst))
    return BlockPlan(missing, tuple(sorted(dst)), sum(data[key] for key in missing))
