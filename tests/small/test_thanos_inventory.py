"""Check migration triage against source manifests rather than listings alone."""

import pytest

from scripts.thanos_migration.inventory import BAD_BLOCK, BlockPlan, reconcile_block

UID = "01M9841ZC2K9EPK1WHACK9WMPX"
INDEX = f"{UID}/index"
CHUNK = f"{UID}/chunks/000001"
META = f"{UID}/meta.json"
SOURCE = {INDEX: 5, CHUNK: 8, META: 400}
FILES = [
    {"rel_path": "index", "size_bytes": 5},
    {"rel_path": "chunks/000001", "size_bytes": 8},
    {"rel_path": "meta.json"},
]


def manifest() -> dict[str, object]:
    return {"ulid": UID, "thanos": {"segment_files": ["000001"], "files": FILES}}


def test_data_only_size_plan() -> None:
    assert reconcile_block(UID, manifest(), SOURCE, {CHUNK: 8}) == BlockPlan((INDEX,), (CHUNK,), 5)
    assert reconcile_block(UID, manifest(), SOURCE, {INDEX: 5, CHUNK: 8}) == BlockPlan(
        (), (CHUNK, INDEX), 0
    )


@pytest.mark.parametrize(
    "key",
    [
        f"{UID}/deletion-mark.json",
        f"markers/{UID}-deletion-mark.json",
        f"{UID}/no-compact-mark.json",
        f"{UID}/chunks/000002",
    ],
)
def test_unexpected_objects_on_either_side_block_the_plan(key: str) -> None:
    with pytest.raises(ValueError, match=BAD_BLOCK):
        reconcile_block(UID, manifest(), SOURCE | {key: 1}, {})
    with pytest.raises(ValueError, match=BAD_BLOCK):
        reconcile_block(UID, manifest(), SOURCE, {key: 1})


@pytest.mark.parametrize(
    ("source", "destination"),
    [
        ({INDEX: 5, META: 400}, {}),
        (SOURCE, {META: 400}),
        (SOURCE, {INDEX: 4}),
        (SOURCE | {CHUNK: 9}, {}),
    ],
)
def test_incomplete_or_conflicting_listings(
    source: dict[str, int], destination: dict[str, int]
) -> None:
    with pytest.raises(ValueError, match=BAD_BLOCK):
        reconcile_block(UID, manifest(), source, destination)


@pytest.mark.parametrize(
    "files",
    [
        FILES[:-1],
        FILES + FILES[:1],
        [*FILES[1:], {"rel_path": "../index", "size_bytes": 5}],
        [*FILES[1:], {"rel_path": "index", "size_bytes": True}],
    ],
)
def test_invalid_manifest(files: list[dict[str, object]]) -> None:
    meta = {"ulid": UID, "thanos": {"segment_files": ["000001"], "files": files}}
    with pytest.raises(ValueError, match=BAD_BLOCK):
        reconcile_block(UID, meta, SOURCE, {})


@pytest.mark.parametrize("segments", [[], ["000002"], ["000001", "000001"]])
def test_segments_must_be_contiguous(segments: list[str]) -> None:
    meta = {"ulid": UID, "thanos": {"segment_files": segments, "files": FILES}}
    with pytest.raises(ValueError, match=BAD_BLOCK):
        reconcile_block(UID, meta, SOURCE, {})
