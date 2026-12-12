"""Exercise conditional S3 reads with a local stream and a synthetic client."""

import io
from unittest.mock import Mock

import pytest

from scripts.thanos_migration.source import WARM_ENDPOINT, WORKSHOP_BUCKET, conditional_body


def test_conditional_read_releases_body() -> None:
    client = Mock()
    client.meta.endpoint_url = WARM_ENDPOINT
    data = io.BytesIO(b"chunk")
    client.get_object.return_value = {"Body": data, "ETag": "v1"}
    with conditional_body(client, "key", "v1") as body:
        assert body.read(5) == b"chunk"
        assert body.headers == {"ETag": "v1"}
    assert data.closed
    client.get_object.assert_called_once_with(Bucket=WORKSHOP_BUCKET, Key="key", IfMatch="v1")


def test_missing_or_unreadable_body_does_not_mask_read_failures() -> None:
    client = Mock()
    client.meta.endpoint_url = WARM_ENDPOINT
    failure = OSError("conditional GET failed")
    client.get_object.side_effect = failure
    with (
        pytest.raises(OSError, match="conditional GET failed"),
        conditional_body(client, "key", "v1"),
    ):
        pytest.fail("unexpected read")
    client.get_object.side_effect = None
    for response in ({}, {"Body": None}):
        client.get_object.return_value = response
        with (
            pytest.raises(TypeError, match="missing source body"),
            conditional_body(client, "key", "v1"),
        ):
            pytest.fail("unexpected read")
    malformed = Mock(spec=["close"])
    client.get_object.return_value = {"Body": malformed, "ETag": "v1"}
    with (
        pytest.raises(TypeError, match="unreadable source body"),
        conditional_body(client, "key", "v1"),
    ):
        pytest.fail("unexpected read")
    malformed.close.assert_called_once_with()
    stale = io.BytesIO(b"old")
    client.get_object.return_value = {"Body": stale, "ETag": "wrong"}
    with (
        pytest.raises(ValueError, match="source version changed"),
        conditional_body(client, "key", "v1"),
    ):
        pytest.fail("unexpected read")
    assert stale.closed
