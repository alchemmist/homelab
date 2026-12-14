"""Exercise final block comparison with synthetic versioned stores, never production."""

import hashlib
import io
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from scripts.thanos_migration.block_check import DataVersion, compare_block
from scripts.thanos_migration.readback import ENDPOINT
from scripts.thanos_migration.source import WARM_ENDPOINT, WORKSHOP_BUCKET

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
