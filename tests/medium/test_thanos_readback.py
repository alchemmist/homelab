"""Exercise S5 readback using synthetic S3 streams only."""

import hashlib
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.thanos_migration.readback import ENDPOINT, compare_existing, verify
from scripts.thanos_migration.source import WARM_ENDPOINT, WORKSHOP_BUCKET

KEY = "01M9841ZC2K9EPK1WHACK9WMPX/chunks/000001"
DIGEST = hashlib.sha256(b"abc").hexdigest()
STAGED = (KEY, 3, '"source-2"', DIGEST)
VERSION = '"dest"'


def client_for(data: bytes, version: str = VERSION) -> Mock:
    """Use the expected length even when the response body is corrupt."""
    client = Mock()
    client.meta.endpoint_url = ENDPOINT
    client.get_object.return_value = {"Body": io.BytesIO(data), "ETag": version, "ContentLength": 3}
    return client


def test_readback_is_version_bound_and_immutable(tmp_path: Path) -> None:
    for _ in range(2):
        client = client_for(b"abc")
        verify(client, STAGED, VERSION, lambda: True, tmp_path)
        client.get_object.assert_called_once_with(Bucket=WORKSHOP_BUCKET, Key=KEY, IfMatch=VERSION)
        assert client.get_object.return_value["Body"].closed
    (proof,) = (tmp_path / "destination-evidence").iterdir()
    other = '"changed"'
    with pytest.raises(ValueError, match="conflicting"):
        verify(client_for(b"abc", other), STAGED, other, lambda: True, tmp_path)
    assert json.loads(proof.read_bytes()) == [KEY, 3, STAGED[2], VERSION, DIGEST]


@pytest.mark.parametrize("data", [b"ab", b"abd", b"abcd"])
def test_corruption_never_counts(tmp_path: Path, data: bytes) -> None:
    client = client_for(data)
    with pytest.raises(ValueError, match="destination"):
        verify(client, STAGED, VERSION, lambda: True, tmp_path)
    assert client.get_object.return_value["Body"].closed
    assert not list(tmp_path.rglob("*.json"))


def test_wrong_version_closes_without_receipt(tmp_path: Path) -> None:
    client = client_for(b"abc", '"stale"')
    with pytest.raises(ValueError, match="metadata"):
        verify(client, STAGED, VERSION, lambda: True, tmp_path)
    assert client.get_object.return_value["Body"].closed
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("before_pause", range(4))
def test_lease_loss_refuses_evidence(tmp_path: Path, before_pause: int) -> None:
    client = client_for(b"abc")
    healthy = Mock(side_effect=[True] * before_pause + [False])
    with pytest.raises(RuntimeError, match="paused"):
        verify(client, STAGED, VERSION, healthy, tmp_path)
    if before_pause:
        assert client.get_object.return_value["Body"].closed
    else:
        client.get_object.assert_not_called()
    assert not list(tmp_path.rglob("*.json"))


def test_reject_unsafe_requests_before_io(tmp_path: Path) -> None:
    client = client_for(b"abc")
    with pytest.raises(ValueError, match="data object"):
        verify(
            client,
            (KEY.split("/", maxsplit=1)[0] + "/meta.json", 3, STAGED[2], DIGEST),
            VERSION,
            lambda: True,
            tmp_path,
        )
    with pytest.raises(ValueError, match="version"):
        verify(client, STAGED, "*", lambda: True, tmp_path)
    client.meta.endpoint_url = "https://thanos-warm-api:9000"
    with pytest.raises(ValueError, match="endpoint"):
        verify(client, STAGED, VERSION, lambda: True, tmp_path)
    client.get_object.assert_not_called()


def test_destination_proof_cannot_alias_staging(tmp_path: Path) -> None:
    staged = tmp_path / "staging-evidence"
    staged.mkdir()
    (tmp_path / "destination-evidence").symlink_to(staged, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe evidence directory"):
        verify(client_for(b"abc"), STAGED, VERSION, lambda: True, tmp_path)
    assert not list(staged.iterdir())


PAIR = (KEY, 3, STAGED[2], VERSION)
OBSERVED = ((3, STAGED[2]), (3, VERSION))


def source_for(data: bytes) -> Mock:
    source = client_for(data, STAGED[2])
    source.meta.endpoint_url = WARM_ENDPOINT
    return source


def test_compare_existing_is_read_only_without_payload_staging(tmp_path: Path) -> None:
    source, destination = source_for(b"abc"), client_for(b"abc")
    refresh = Mock(return_value=OBSERVED)
    assert compare_existing(source, destination, PAIR, lambda: True, refresh, tmp_path) == DIGEST
    for client, tag in ((source, STAGED[2]), (destination, VERSION)):
        client.get_object.assert_called_once_with(Bucket=WORKSHOP_BUCKET, Key=KEY, IfMatch=tag)
        client.put_object.assert_not_called()
        assert client.get_object.return_value["Body"].closed
    (proof,) = (path for path in tmp_path.rglob("*") if path.is_file())
    assert json.loads(proof.read_bytes()) == [*PAIR, DIGEST]


@pytest.mark.parametrize("before_drift", range(3))
def test_comparison_rechecks_both_versions(tmp_path: Path, before_drift: int) -> None:
    source, destination = source_for(b"abc"), client_for(b"abc")
    refresh = Mock(side_effect=[OBSERVED] * before_drift + [(OBSERVED[0], None)])
    with pytest.raises(ValueError, match="inventory changed"):
        compare_existing(source, destination, PAIR, lambda: True, refresh, tmp_path)
    assert not list(tmp_path.rglob("*.json"))
    if not before_drift:
        source.get_object.assert_not_called()
    if before_drift in (0, 1):
        destination.get_object.assert_not_called()


@pytest.mark.parametrize("data", [b"ab", b"abd", b"abcd"])
def test_source_corruption_cannot_pass_comparison(tmp_path: Path, data: bytes) -> None:
    source = source_for(data)
    with pytest.raises(ValueError, match=r"stream|digest"):
        compare_existing(
            source, client_for(b"abc"), PAIR, lambda: True, Mock(return_value=OBSERVED), tmp_path
        )
    assert source.get_object.return_value["Body"].closed
    assert not list(tmp_path.rglob("*.json"))


def test_comparison_stops_during_source_read(tmp_path: Path) -> None:
    source, destination = source_for(b"abc"), client_for(b"abc")
    healthy = Mock(side_effect=[True, True, True, False])
    with pytest.raises(RuntimeError, match="paused"):
        compare_existing(source, destination, PAIR, healthy, Mock(return_value=OBSERVED), tmp_path)
    assert source.get_object.return_value["Body"].closed
    destination.get_object.assert_not_called()
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize("changed", [(4, STAGED[2]), (3, '"other"'), (3.0, STAGED[2])])
def test_source_drift_after_readback_invalidates_pair(
    tmp_path: Path, changed: tuple[float, str]
) -> None:
    refresh = Mock(side_effect=[OBSERVED, OBSERVED, (changed, OBSERVED[1])])
    with pytest.raises(ValueError, match="inventory changed"):
        compare_existing(
            source_for(b"abc"), client_for(b"abc"), PAIR, lambda: True, refresh, tmp_path
        )
    assert not list(tmp_path.rglob("*.json"))


def test_unapproved_pair_rejected_before_refresh(tmp_path: Path) -> None:
    source, destination = source_for(b"abc"), client_for(b"abc")
    refresh = Mock()
    with pytest.raises(ValueError, match="scope"):
        compare_existing(source, destination, (*STAGED[:3], "*"), lambda: True, refresh, tmp_path)
    with pytest.raises(ValueError, match="endpoint"):
        compare_existing(destination, source, PAIR, lambda: True, refresh, tmp_path)
    refresh.assert_not_called()
    source.get_object.assert_not_called()
    destination.get_object.assert_not_called()
