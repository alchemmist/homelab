"""Exercise the locked staging, create and pinned readback path without credentials."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
from unittest.mock import Mock, call, patch

import pytest

from scripts.thanos_migration.readback import ENDPOINT
from scripts.thanos_migration.source import WARM_ENDPOINT, WORKSHOP_BUCKET
from scripts.thanos_migration.stage import CHUNK_BYTES
from scripts.thanos_migration.transfer import PUT_BYTES_PER_SECOND, Transfer, Upload

KEY = "01M9841ZC2K9EPK1WHACK9WMPX/index"
SOURCE = (3, '"source"')
DEST = (3, '"candidate"')
APPROVED = {KEY: SOURCE}


@pytest.fixture
def clients() -> tuple[Mock, Mock]:
    source, dest = Mock(), Mock()
    source.meta.endpoint_url = WARM_ENDPOINT
    source.get_object.return_value = {"Body": io.BytesIO(b"abc"), "ETag": SOURCE[1]}
    dest.meta.endpoint_url = ENDPOINT
    dest.get_object.return_value = {"Body": io.BytesIO(b"abc"), "ETag": DEST[1], "ContentLength": 3}
    return source, dest


def test_create_then_verify(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    refresh = Mock(side_effect=[(SOURCE, None), (SOURCE, DEST)])

    def upload(**request: object) -> dict[str, str]:

        stream = request.pop("Body")
        assert isinstance(stream, Upload)
        assert stream.read() == b"abc"
        assert stream.read() == b""
        assert request == {
            "Key": KEY,
            "Bucket": WORKSHOP_BUCKET,
            "IfNoneMatch": "*",
            "ContentLength": SOURCE[0],
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(b"abc").digest()).decode(),
        }
        return {"ETag": DEST[1]}

    dest.put_object.side_effect = upload
    worker = Transfer(tmp_path, dest, lambda: True, refresh)
    assert worker.run(source, APPROVED, create=True) == SOURCE[0]
    source.get_object.assert_called_once_with(Key=KEY, Bucket=WORKSHOP_BUCKET, IfMatch=SOURCE[1])
    dest.get_object.assert_called_once_with(Key=KEY, Bucket=WORKSHOP_BUCKET, IfMatch=DEST[1])
    assert list((tmp_path / "destination-evidence").iterdir())


def test_resume_only_verifies_existing(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    worker = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, None)))
    with pytest.raises(FileNotFoundError, match="verification-only"):
        worker.run(source, APPROVED)
    worker = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, DEST)))
    assert worker.run(source, APPROVED, create=True) == SOURCE[0]
    source.get_object.assert_called_once()
    dest.put_object.assert_not_called()
    dest.get_object.assert_called_once()


@pytest.mark.parametrize("error", [TimeoutError, FileExistsError])
def test_uncertain_write_stops(
    tmp_path: Path, clients: tuple[Mock, Mock], error: type[OSError]
) -> None:
    source, dest = clients
    dest.put_object.side_effect = error
    worker = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, None)))
    with pytest.raises(error):
        worker.run(source, APPROVED, create=True)
    dest.put_object.assert_called_once()
    dest.get_object.assert_not_called()
    assert not list((tmp_path / "destination-evidence").glob("*.json"))
    assert (tmp_path / "objects" / KEY).read_bytes() == b"abc"
    resumed = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, DEST)))
    assert resumed.run(source, APPROVED) == SOURCE[0]
    source.get_object.assert_called_once()
    dest.put_object.assert_called_once()
    dest.get_object.assert_called_once()


def test_check_both_inventory_boundaries(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    for current in [(DEST, None), (SOURCE, (4, DEST[1]))]:
        with pytest.raises(ValueError, match=r"source changed|size conflict"):
            Transfer(tmp_path, dest, lambda: True, Mock(return_value=current)).run(
                source, APPROVED, create=True
            )
    refresh = Mock(side_effect=[(SOURCE, DEST), (SOURCE, None)])
    with pytest.raises(ValueError, match="destination changed"):
        Transfer(tmp_path, dest, lambda: True, refresh).run(source, APPROVED)
    dest.put_object.assert_not_called()
    assert not list((tmp_path / "destination-evidence").glob("*.json"))


def test_reject_entire_scope_before_io(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    worker = Transfer(tmp_path, dest, lambda: True, Mock())
    with pytest.raises(ValueError, match="invalid approved object"):
        worker.run(source, {**APPROVED, KEY.replace("index", "meta.json"): SOURCE}, create=True)
    source.get_object.assert_not_called()
    dest.put_object.assert_not_called()


def test_lease_expires_during_upload(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    healthy = Mock(return_value=True)

    def upload(**request: object) -> None:
        stream = request["Body"]
        assert isinstance(stream, Upload)
        assert stream.read(1) == b"a"
        healthy.return_value = False
        stream.read(1)
        pytest.fail("released bytes after lease expiry")

    dest.put_object.side_effect = upload
    worker = Transfer(tmp_path, dest, healthy, Mock(return_value=(SOURCE, None)))
    with pytest.raises(RuntimeError, match="paused"):
        worker.run(source, APPROVED, create=True)
    dest.get_object.assert_not_called()
    assert not (tmp_path / "destination-evidence").exists()


def test_same_size_staging_change_before_put(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients

    def observe(key: str) -> tuple[tuple[int, str], None]:
        """Change the staged payload before creation, preserving its three-byte size."""
        path = tmp_path / "objects" / key
        assert path.read_bytes() == b"abc"
        assert path.write_bytes(b"xyz") == SOURCE[0]
        return SOURCE, None

    with pytest.raises(ValueError, match="staged content changed"):
        Transfer(tmp_path, dest, lambda: True, observe).run(source, APPROVED, create=True)
    dest.put_object.assert_not_called()


def test_rename_during_put_aborts_without_retry(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients

    def upload(**request: object) -> dict[str, str]:
        stream = request["Body"]
        assert isinstance(stream, Upload)
        replacement = tmp_path / "replacement"
        replacement.write_bytes(b"xyz")
        replacement.replace(tmp_path / "objects" / KEY)
        assert stream.read() == b"abc"
        return {"ETag": DEST[1]}

    dest.put_object.side_effect = upload
    worker = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, None)))
    with pytest.raises(ValueError, match="staged path replaced"):
        worker.run(source, APPROVED, create=True)
    dest.put_object.assert_called_once()
    dest.get_object.assert_not_called()
    assert not (tmp_path / "destination-evidence").exists()


@pytest.mark.parametrize("sizes", [(1, 2), (2, 20)])
def test_put_budget_uses_delivered_bytes(sizes: tuple[int, int]) -> None:
    stream = Upload(io.BytesIO(b"abc"), Mock())
    with patch("scripts.thanos_migration.transfer.time.sleep") as sleep:
        chunks = [stream.read(size) for size in sizes]
        assert stream.read() == b""
    assert b"".join(chunks) == b"abc"
    assert sleep.call_args_list == [call(len(chunk) / PUT_BYTES_PER_SECOND) for chunk in chunks]


@pytest.mark.parametrize(
    ("observed_tag", "observed_length"),
    [('"other-valid-version"', SOURCE[0]), (DEST[1], SOURCE[0] + 1)],
    ids=["same-length-different-etag", "same-etag-different-length"],
)
def test_created_version_must_match_readback(
    tmp_path: Path, clients: tuple[Mock, Mock], observed_tag: str, observed_length: int
) -> None:
    source, dest = clients
    created = DEST[1]
    dest.put_object.return_value = {"ETag": created}
    dest.get_object.return_value.update(ETag=observed_tag, ContentLength=observed_length)
    worker = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, None)))
    with pytest.raises(ValueError, match="metadata mismatch"):
        worker.run(source, APPROVED, create=True)
    dest.get_object.assert_called_once_with(Key=KEY, Bucket=WORKSHOP_BUCKET, IfMatch=created)
    assert dest.get_object.return_value["Body"].closed
    assert not (tmp_path / "destination-evidence").exists()


def test_resume_after_final_version_drift(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    changed = (SOURCE[0], '"changed"')
    refresh = Mock(
        side_effect=[(SOURCE, DEST), (SOURCE, changed), (SOURCE, changed), (SOURCE, changed)]
    )
    worker = Transfer(tmp_path, dest, lambda: True, refresh)
    with pytest.raises(ValueError, match="destination changed"):
        worker.run(source, APPROVED)
    assert not (tmp_path / "destination-evidence").exists()
    dest.get_object.return_value = {
        "Body": io.BytesIO(b"abc"),
        "ETag": changed[1],
        "ContentLength": SOURCE[0],
    }
    assert worker.run(source, APPROVED) == SOURCE[0]
    source.get_object.assert_called_once()
    dest.put_object.assert_not_called()
    assert dest.get_object.call_args_list == [
        call(Key=KEY, Bucket=WORKSHOP_BUCKET, IfMatch=version) for version in (DEST[1], changed[1])
    ]
    (receipt,) = (tmp_path / "destination-evidence").iterdir()
    assert json.loads(receipt.read_bytes())[3] == changed[1]


def test_zero_and_negative_upload_reads() -> None:
    gate = Mock()
    stream = Upload(io.BytesIO(b"a" * (CHUNK_BYTES + 1)), gate)
    with patch("scripts.thanos_migration.transfer.time.sleep") as sleep:
        assert stream.read(0) == b""
        gate.assert_called_once_with()
        sleep.assert_not_called()
        assert stream.read(-1) == b"a" * CHUNK_BYTES
        sleep.assert_called_once_with(CHUNK_BYTES / PUT_BYTES_PER_SECOND)
        assert stream.read() == b"a"


def test_rename_after_open_prevents_put(tmp_path: Path, clients: tuple[Mock, Mock]) -> None:
    source, dest = clients
    path = tmp_path / "objects" / KEY
    original = os.fstat
    swapped = False

    def swap(fd: int) -> os.stat_result:
        nonlocal swapped
        info = original(fd)
        if not swapped and path.exists() and os.path.samestat(info, path.lstat()):
            replacement = tmp_path / "new-inode"
            replacement.write_bytes(b"abc")
            replacement.replace(path)
            swapped = True
        return info

    worker = Transfer(tmp_path, dest, lambda: True, Mock(return_value=(SOURCE, None)))
    with (
        patch("scripts.thanos_migration.transfer.os.fstat", side_effect=swap),
        pytest.raises(ValueError, match="staged path replaced before PUT"),
    ):
        worker.run(source, APPROVED, create=True)
    assert swapped
    dest.put_object.assert_not_called()
    dest.get_object.assert_not_called()
