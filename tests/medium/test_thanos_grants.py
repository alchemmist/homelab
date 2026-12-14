"""Verify independent S5 authorization with synthetic, non-network fixtures."""

import base64
import hashlib
from datetime import UTC, datetime
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

from scripts.thanos_migration.grants import TTL_SECONDS, Approval, BatchIssuer
from scripts.thanos_migration.readback import ENDPOINT
from scripts.thanos_migration.source import WORKSHOP_BUCKET

KEY = "01M9841ZC2K9EPK1WHACK9WMPX/index"
SOURCE = (3, '"source"')
DEST = (3, '"dest"')
DIGEST = hashlib.sha256(b"abc").hexdigest()
CHECKSUM = base64.b64encode(bytes.fromhex(DIGEST)).decode()
PUT = {"content-length": "3", "if-none-match": "*", "x-amz-checksum-sha256": CHECKSUM}
GET = {"if-match": DEST[1]}


def signer(headers: dict[str, str], ttl: int = TTL_SECONDS) -> Mock:
    client = Mock()
    client.meta.endpoint_url = ENDPOINT
    query = urlencode(
        {
            "X-Amz-Date": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-SignedHeaders": ";".join(sorted({"host", *headers})),
            "X-Amz-Credential": "synthetic",
            "X-Amz-Signature": "a" * 64,
            "X-Amz-Expires": str(ttl),
        }
    )
    client.generate_presigned_url.return_value = f"{ENDPOINT}/{WORKSHOP_BUCKET}/{KEY}?{query}"
    return client


def test_create_uses_independent_receipt() -> None:
    client = signer(PUT)
    scope = {KEY: Approval(*SOURCE, DIGEST, allow_create=True)}
    issuer = BatchIssuer(client, scope, lambda: True, Mock(return_value=(SOURCE, None)))
    scope.clear()
    issuer("PUT", KEY, PUT)
    client.generate_presigned_url.assert_called_once_with(
        "put_object",
        Params={
            "Bucket": WORKSHOP_BUCKET,
            "Key": KEY,
            "ContentLength": SOURCE[0],
            "ChecksumSHA256": CHECKSUM,
            "IfNoneMatch": "*",
        },
        ExpiresIn=TTL_SECONDS,
    )


def test_default_is_read_only() -> None:
    client = signer(GET)
    refresh = Mock(side_effect=[(SOURCE, None), (SOURCE, DEST)])
    issuer = BatchIssuer(client, {KEY: Approval(*SOURCE, DIGEST)}, lambda: True, refresh)
    with pytest.raises(ValueError, match="outside approved"):
        issuer("PUT", KEY, PUT)
    issuer("GET", KEY, GET)
    client.generate_presigned_url.assert_called_once_with(
        "get_object",
        Params={"Bucket": WORKSHOP_BUCKET, "Key": KEY, "IfMatch": DEST[1]},
        ExpiresIn=TTL_SECONDS,
    )


@pytest.mark.parametrize(
    ("method", "headers", "candidate"),
    [
        ("PUT", PUT, DEST),
        ("PUT", {**PUT, "content-length": "4"}, None),
        ("PUT", {**PUT, "x-amz-checksum-sha256": "other"}, None),
        ("PUT", {**PUT, "if-none-match": ""}, None),
        ("GET", GET, None),
        ("GET", GET, (4, DEST[1])),
        ("GET", GET, SOURCE),
        ("DELETE", {}, DEST),
    ],
)
def test_denied_before_signing(
    method: str, headers: dict[str, str], candidate: tuple[int, str] | None
) -> None:
    client = signer(headers)
    issuer = BatchIssuer(
        client,
        {KEY: Approval(*SOURCE, DIGEST, allow_create=True)},
        lambda: True,
        Mock(return_value=(SOURCE, candidate)),
    )
    with pytest.raises(ValueError, match="outside approved"):
        issuer(method, KEY, headers)
    client.generate_presigned_url.assert_not_called()


@pytest.mark.parametrize("checks", range(3))
def test_lease_failure_never_releases_grant(checks: int) -> None:
    client = signer(GET)
    issuer = BatchIssuer(
        client,
        {KEY: Approval(*SOURCE, DIGEST)},
        Mock(side_effect=[True] * checks + [False]),
        Mock(return_value=(SOURCE, DEST)),
    )
    with pytest.raises(RuntimeError, match="paused"):
        issuer("GET", KEY, GET)


def test_source_and_scope_drift() -> None:
    client = signer(GET)
    refresh = Mock(return_value=(DEST, DEST))
    issuer = BatchIssuer(client, {KEY: Approval(*SOURCE, DIGEST)}, lambda: True, refresh)
    for key in [KEY.replace("index", "chunks/000001"), KEY]:
        with pytest.raises(ValueError, match="outside approved"):
            issuer("GET", key, GET)
    refresh.assert_called_once_with(KEY)
    client.generate_presigned_url.assert_not_called()


def test_reject_unsafe_signer_output() -> None:
    for client in (signer(GET, TTL_SECONDS + 1), signer({})):
        issuer = BatchIssuer(
            client,
            {KEY: Approval(*SOURCE, DIGEST)},
            lambda: True,
            Mock(return_value=(SOURCE, DEST)),
        )
        with pytest.raises(ValueError, match="invalid destination grant"):
            issuer("GET", KEY, GET)
