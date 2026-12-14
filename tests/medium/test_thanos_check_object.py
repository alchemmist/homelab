"""Exercise the single-object command without access to any real bucket or lease."""

import hashlib
import io
import json
import os
import sys
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.thanos_migration import check_object as check
from scripts.thanos_migration.prepare_review import prepare
from scripts.thanos_migration.readback import ENDPOINT
from scripts.thanos_migration.source import WARM_ENDPOINT, WORKSHOP_BUCKET

UID = "01M9841ZC2K9EPK1WHACK9WMPX"
KEY = f"{UID}/index"
META = f"{UID}/meta.json"
CHUNK = f"{UID}/chunks/000001"
REVIEW = check.Review(
    "test",
    KEY,
    3,
    '"src"',
    '"dest"',
    '"meta"',
    {
        "ulid": UID,
        "thanos": {
            "files": [
                {"rel_path": "meta.json"},
                {"rel_path": "index", "size_bytes": 3},
                {"rel_path": "chunks/000001", "size_bytes": 7},
            ],
            "segment_files": ["000001"],
        },
    },
)


def reader(endpoint: str) -> Mock:
    client = Mock()
    client.meta.endpoint_url = endpoint
    source = endpoint == WARM_ENDPOINT
    tag = REVIEW.source_tag if source else REVIEW.candidate_tag
    client.get_object.return_value = {"Body": io.BytesIO(b"abc"), "ContentLength": 3, "ETag": tag}

    def page(**params: str) -> dict[str, object]:
        prefix = params["Prefix"]
        objects = {KEY: (3, tag)}
        if source:
            objects.update({META: (420, REVIEW.metadata_tag), CHUNK: (7, '"chunk"')})
        rows = [
            {"Key": key, "Size": size, "ETag": version}
            for key, (size, version) in objects.items()
            if key.startswith(prefix)
        ]
        return {
            "Name": params["Bucket"],
            "Prefix": prefix,
            "IsTruncated": False,
            "Contents": rows,
            "KeyCount": len(rows),
        }

    client.list_objects_v2.side_effect = page
    return client


@pytest.fixture(autouse=True)
def bind_review(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps(asdict(REVIEW)).encode()
    monkeypatch.setenv("CHECK_REVIEW_SHA256", hashlib.sha256(raw).hexdigest())
    monkeypatch.setenv("CHECK_RUN_ID", REVIEW.run_id)


def test_read_only_command(tmp_path: Path) -> None:
    source, candidate = reader(WARM_ENDPOINT), reader(ENDPOINT)
    with (
        patch.object(check, "Path", side_effect=lambda name: tmp_path / Path(name).name),
        patch.object(check, "HealthLease", return_value=lambda: True),
        patch.object(check, "_reader", side_effect=[source, candidate]),
        patch.object(sys, "argv", ["verify"]),
    ):
        (tmp_path / "object.json").write_text(json.dumps(asdict(REVIEW)))
        (tmp_path / "evidence").mkdir()
        assert check.run() == REVIEW.size
    for client, tag in [(source, REVIEW.source_tag), (candidate, REVIEW.candidate_tag)]:
        client.close.assert_called_once()
        client.get_object.assert_called_once_with(Bucket=WORKSHOP_BUCKET, Key=KEY, IfMatch=tag)
        client.put_object.assert_not_called()
    (proof,) = (tmp_path / "evidence" / "destination-evidence").glob("*.json")
    assert json.loads(proof.read_bytes())[:4] == [KEY, 3, REVIEW.source_tag, REVIEW.candidate_tag]


@pytest.mark.parametrize(
    "drift", ["truncated", "marker", "meta", "wrong-prefix", "count", "duplicate"]
)
def test_final_inventory_drift_never_yields_evidence(tmp_path: Path, drift: str) -> None:
    source, candidate = reader(WARM_ENDPOINT), reader(ENDPOINT)
    page = source.list_objects_v2.side_effect

    def changed(**params: str) -> dict[str, object]:
        result = page(**params)
        if not candidate.get_object.called:
            return dict(result)
        if drift == "marker" and params["Prefix"].startswith("markers/"):
            result.update(
                KeyCount=1,
                Contents=[
                    {"Key": f"markers/{UID}-deletion-mark.json", "Size": 5, "ETag": '"marker"'}
                ],
            )
        if params["Prefix"] == f"{UID}/":
            if drift == "truncated":
                result["IsTruncated"] = True
            if drift == "meta":
                result["Contents"][1]["ETag"] = '"changed"'
            if drift == "wrong-prefix":
                result["Prefix"] = "other/"
            if drift == "count":
                result["KeyCount"] = 0
            if drift == "duplicate":
                result["Contents"].append(result["Contents"][0])
                result["KeyCount"] += 1
        return dict(result)

    source.list_objects_v2.side_effect = changed
    with pytest.raises(ValueError, match="block inventory"):
        REVIEW.verify(source, candidate, lambda: True, tmp_path)
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("endpoint", [WARM_ENDPOINT, ENDPOINT])
def test_sdk_request_budget(tmp_path: Path, endpoint: str) -> None:
    settings = {
        "config": {
            "endpoint": endpoint.removeprefix("https://"),
            "bucket": WORKSHOP_BUCKET,
            "access_key": "synthetic",
            "secret_key": "synthetic",
        }
    }
    (tmp_path / "objstore.yml").write_text(json.dumps(settings))
    sdk = Mock()
    with patch("importlib.import_module", return_value=sdk):
        client = check._reader(tmp_path, endpoint, REVIEW)
    event, restrict = sdk.client.return_value.meta.events.register.call_args.args
    assert event == "before-send.s3"
    assert client is sdk.client.return_value
    base = f"{endpoint}/{WORKSHOP_BUCKET}"
    listings = [f"{base}?list-type=2&prefix={prefix}" for prefix in (f"{UID}/", f"markers/{UID}-")]
    urls = listings * 3
    urls.insert(len(listings) if endpoint == WARM_ENDPOINT else 2 * len(listings), f"{base}/{KEY}")
    for url in urls:
        restrict(Mock(method="GET", url=url))
    with pytest.raises(ValueError, match="block inventory"):
        restrict(Mock(method="GET", url=urls[-1]))


def test_denied_lease_never_opens_clients(tmp_path: Path) -> None:
    path = tmp_path / "object.json"
    path.write_text(json.dumps(asdict(REVIEW)))
    with (
        patch.object(check, "Path", return_value=path),
        patch.object(check, "HealthLease", return_value=lambda: False),
        patch.object(check, "_reader") as open_reader,
        patch.object(sys, "argv", ["verify"]),
        pytest.raises(RuntimeError, match="paused"),
    ):
        check.run()
    open_reader.assert_not_called()


@pytest.mark.parametrize("name", ["CHECK_RUN_ID", "CHECK_REVIEW_SHA256"])
def test_job_binding_denied_before_lease_or_storage(tmp_path: Path, name: str) -> None:
    path = tmp_path / "object.json"
    path.write_text(json.dumps(asdict(REVIEW)))
    with (
        patch.dict(os.environ, {name: "wrong"}),
        patch.object(check, "Path", return_value=path),
        patch.object(check, "HealthLease") as lease,
        patch.object(check, "_reader") as reader_factory,
        patch.object(sys, "argv", ["verify"]),
        pytest.raises(ValueError, match="block inventory"),
    ):
        check.run()
    reader_factory.assert_not_called()
    lease.assert_not_called()


def metadata_reader() -> Mock:
    source = reader(WARM_ENDPOINT)
    raw = json.dumps(REVIEW.metadata).encode().ljust(420)
    source.get_object.return_value = {
        "Body": io.BytesIO(raw),
        "ContentLength": 420,
        "ETag": REVIEW.metadata_tag,
    }
    return source


def test_prepare_reads_only_pinned_metadata() -> None:
    source, candidate = metadata_reader(), reader(ENDPOINT)
    raw = prepare(replace(REVIEW, metadata={}), source, candidate, lambda: True)
    assert json.loads(raw) == asdict(REVIEW)
    source.get_object.assert_called_once_with(
        Bucket=WORKSHOP_BUCKET, Key=META, IfMatch=REVIEW.metadata_tag
    )
    candidate.get_object.assert_not_called()
    assert source.list_objects_v2.call_count == candidate.list_objects_v2.call_count == 4


@pytest.mark.parametrize("bad", [b"{}", b"x" * 421, b'{"ulid":"a","ulid":"b"}'.ljust(420)])
def test_prepare_rejects_bad_metadata(bad: bytes) -> None:
    source = metadata_reader()
    stream = io.BytesIO(bad)
    source.get_object.return_value["Body"] = stream
    with pytest.raises(ValueError):
        prepare(REVIEW, source, reader(ENDPOINT), lambda: True)
    assert stream.closed


def test_prepare_stops_on_health_loss() -> None:
    source = metadata_reader()
    with pytest.raises(RuntimeError):
        prepare(REVIEW, source, reader(ENDPOINT), Mock(side_effect=[True] * 5 + [False]))
    assert source.get_object.return_value["Body"].closed


def test_prepare_rejects_late_candidate_drift() -> None:
    candidate = reader(ENDPOINT)
    page = candidate.list_objects_v2(Bucket=WORKSHOP_BUCKET, Prefix=f"{UID}/")
    markers = candidate.list_objects_v2(Bucket=WORKSHOP_BUCKET, Prefix=f"markers/{UID}-")
    changed = {**page, "Contents": [{**page["Contents"][0], "ETag": '"other"'}]}
    candidate.list_objects_v2.side_effect = [page, markers, changed, markers]
    with pytest.raises(ValueError):
        prepare(REVIEW, metadata_reader(), candidate, lambda: True)
