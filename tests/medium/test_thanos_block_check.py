"""Exercise final block comparison with synthetic versioned stores, never production."""

import hashlib
import io
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.thanos_migration.block_check import DataVersion, compare_block
from scripts.thanos_migration.pilot import missing_object_refresh
from scripts.thanos_migration.readback import ENDPOINT
from scripts.thanos_migration.source import WARM_ENDPOINT, WORKSHOP_BUCKET
from scripts.thanos_migration.transfer import Transfer, Upload

UID = "01M9841ZC2K9EPK1WHACK9WMPX"
META = f"{UID}/meta.json"
INDEX = f"{UID}/index"
CHUNK = f"{UID}/chunks/000001"
MARK = f"markers/{UID}-deletion-mark.json"
MANIFEST = json.dumps(
    {
        "ulid": UID,
        "thanos": {
            "segment_files": ["000001"],
            "files": [
                {"rel_path": "meta.json"},
                {"rel_path": "index", "size_bytes": 3},
                {"rel_path": "chunks/000001", "size_bytes": 4},
            ],
        },
    }
).encode()
DATA = {INDEX: b"abc", CHUNK: b"data"}
APPROVED = {
    key: DataVersion(len(blob), '"src"', '"dst"', hashlib.sha256(blob).hexdigest())
    for key, blob in DATA.items()
}


def store(endpoint: str) -> Mock:
    client = Mock()
    client.meta.endpoint_url = endpoint
    client.objects = dict(DATA)
    client.tag = '"dst"'
    if endpoint == WARM_ENDPOINT:
        client.objects[META] = MANIFEST
        client.tag = '"src"'

    def listing(**args: str) -> dict[str, object]:
        rows = [
            {"Key": key, "Size": len(blob), "ETag": client.tag}
            for key, blob in client.objects.items()
            if key.startswith(args["Prefix"])
        ]
        return {
            "Contents": rows,
            "KeyCount": len(rows),
            "IsTruncated": False,
            "Name": args["Bucket"],
            "Prefix": args["Prefix"],
        }

    def read(**args: str) -> dict[str, object]:
        assert args["Bucket"] == WORKSHOP_BUCKET and args["IfMatch"] == client.tag
        blob = client.objects[args["Key"]]
        return {"Body": io.BytesIO(blob), "ContentLength": len(blob), "ETag": client.tag}

    client.list_objects_v2.side_effect = listing
    client.get_object.side_effect = read
    return client


def test_exact_block_readback() -> None:
    src, dst = store(WARM_ENDPOINT), store(ENDPOINT)
    assert compare_block(UID, '"src"', APPROVED, src, dst, lambda: True) == 7
    assert [c.kwargs["Key"] for c in src.get_object.call_args_list] == [META, CHUNK, INDEX]
    assert [c.kwargs["Key"] for c in dst.get_object.call_args_list] == [CHUNK, INDEX]
    assert src.list_objects_v2.call_count == dst.list_objects_v2.call_count == 6


@pytest.mark.parametrize("bad", [META, MARK, CHUNK, "version", "approval"])
def test_invalid_inventory_denied_before_reads(bad: str) -> None:
    src, dst = store(WARM_ENDPOINT), store(ENDPOINT)
    approved = dict(APPROVED)
    if bad == CHUNK:
        del dst.objects[CHUNK]
    elif bad == "version":
        approved[INDEX] = replace(approved[INDEX], candidate='"changed"')
    elif bad == "approval":
        del approved[INDEX]
    else:
        dst.objects[bad] = b"bad"
    with pytest.raises(ValueError):
        compare_block(UID, '"src"', approved, src, dst, lambda: True)
    src.get_object.assert_not_called()
    dst.get_object.assert_not_called()


@pytest.mark.parametrize("failure", ["equal-corruption", "candidate", "marker", "lease", "version"])
def test_late_failure_never_counts_a_partial_block(failure: str) -> None:
    src, dst = store(WARM_ENDPOINT), store(ENDPOINT)
    if failure == "equal-corruption":
        src.objects[INDEX] = dst.objects[INDEX] = b"bad"
    if failure == "candidate":
        dst.objects[INDEX] = b"bad"

    def gate() -> bool:
        if dst.get_object.call_count == len(DATA):
            if failure == "marker":
                src.objects[MARK] = b"marker"
            if failure == "version":
                dst.tag = '"drift"'
            return failure != "lease"
        return True

    with pytest.raises((ValueError, RuntimeError)):
        compare_block(UID, '"src"', APPROVED, src, dst, gate)
    assert src.get_object.call_count == len(DATA) + 1


def test_missing_chunk_create_readback_then_verify_full_block(tmp_path: Path) -> None:
    src, dst = store(WARM_ENDPOINT), store(ENDPOINT)
    del dst.objects[CHUNK]
    version = (len(DATA[CHUNK]), '"src"')
    refresh = missing_object_refresh(CHUNK, version, '"src"', src, dst, lambda: True)

    def create(**args: object) -> dict[str, str]:
        assert args["IfNoneMatch"] == "*" and args["Key"] == CHUNK and CHUNK not in dst.objects
        stream = args["Body"]
        assert isinstance(stream, Upload)
        dst.objects[CHUNK] = stream.read()
        assert stream.read() == b""
        return {"ETag": '"dst"'}

    dst.put_object.side_effect = create
    worker = Transfer(tmp_path, dst, lambda: True, refresh)
    assert worker.run(src, {CHUNK: version}, create=True) == 4
    dst.put_object.assert_called_once()
    assert dst.objects == DATA
    assert compare_block(UID, '"src"', APPROVED, src, dst, lambda: True) == 7
    with pytest.raises(ValueError):
        missing_object_refresh(CHUNK, version, '"src"', src, dst, lambda: True)


@pytest.mark.parametrize(
    "change", ["source", "marker", "extra", "published", "missing", "other-key", "lease"]
)
def test_single_create_scope_cannot_expand_or_reopen(change: str) -> None:
    src, dst = store(WARM_ENDPOINT), store(ENDPOINT)
    del dst.objects[CHUNK]
    version = (len(DATA[CHUNK]), '"src"')
    allowed = True
    refresh = missing_object_refresh(CHUNK, version, '"src"', src, dst, lambda: allowed)
    dst.objects[CHUNK] = DATA[CHUNK]
    assert refresh(CHUNK) == (version, (4, '"dst"'))
    if change == "source":
        src.tag = '"other"'
    elif change == "marker":
        dst.objects[MARK] = b"x"
    elif change == "extra":
        dst.objects[f"{UID}/chunks/000002"] = b"x"
    elif change == "published":
        dst.objects[META] = MANIFEST
    elif change == "missing":
        del dst.objects[CHUNK]
    elif change == "lease":
        allowed = False
    with pytest.raises((ValueError, RuntimeError)):
        refresh(INDEX if change == "other-key" else CHUNK)
    dst.put_object.assert_not_called()


def test_failed_inventory_read_permanently_closes_attempt() -> None:
    src, dst = store(WARM_ENDPOINT), store(ENDPOINT)
    del dst.objects[CHUNK]
    refresh = missing_object_refresh(CHUNK, (4, '"src"'), '"src"', src, dst, lambda: True)
    with (
        patch.object(dst, "list_objects_v2", side_effect=TimeoutError),
        pytest.raises(TimeoutError),
    ):
        refresh(CHUNK)
    with pytest.raises(ValueError):
        refresh(CHUNK)
