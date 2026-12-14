"""Exercise the candidate TLS transport without real grants, files or sockets."""

import base64
import gc
import hashlib
import io
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import urlencode

import pytest

from scripts.thanos_migration.readback import ENDPOINT, verify
from scripts.thanos_migration.source import WORKSHOP_BUCKET
from scripts.thanos_migration.transfer import Destination, Upload
from scripts.thanos_migration.transport import HOST, ScopedDestination

KEY = "01M9841ZC2K9EPK1WHACK9WMPX/index"
TAG = '"candidate"'
DATA = b"sample"
CHECKSUM = base64.b64encode(hashlib.sha256(DATA).digest()).decode()


def grant(method: str, key: str, headers: dict[str, str]) -> str:
    assert method in {"PUT", "GET"}
    query = urlencode(
        {
            "X-Amz-Date": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-SignedHeaders": ";".join(sorted({"host", *headers})),
            "X-Amz-Credential": "synthetic",
            "X-Amz-Signature": "a" * 64,
            "X-Amz-Expires": "60",
        }
    )
    return f"{ENDPOINT}/{WORKSHOP_BUCKET}/{key}?{query}"


def client() -> ScopedDestination:
    with patch("ssl.create_default_context") as tls:
        dest = ScopedDestination(Path("fixture.pem"), grant, lambda: True)
        tls.assert_called_once_with(cafile="fixture.pem")
        return dest


def create(dest: Destination, data: bytes = DATA) -> dict[str, object]:
    return dest.put_object(
        Bucket=WORKSHOP_BUCKET,
        Key=KEY,
        IfNoneMatch="*",
        ContentLength=len(DATA),
        ChecksumSHA256=CHECKSUM,
        Body=Upload(io.BytesIO(data), Mock()),
    )


def test_bound_create_and_readback(tmp_path: Path) -> None:
    dest = client()
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.__enter__.return_value = response
        response.status = 200
        response.getheader.side_effect = {"ETag": TAG, "Content-Length": str(len(DATA))}.get
        response.read.side_effect = [DATA, b""]
        assert create(dest) == {"ETag": TAG}
        verify(
            dest,
            (KEY, len(DATA), '"source"', hashlib.sha256(DATA).hexdigest()),
            TAG,
            lambda: True,
            tmp_path,
        )
        assert all(c.args == (HOST,) for c in connect.call_args_list)
        assert conn.putheader.call_args_list == [
            call("content-length", str(len(DATA))),
            call("if-none-match", "*"),
            call("x-amz-checksum-sha256", CHECKSUM),
            call("if-match", TAG),
        ]
        conn.send.assert_called_once_with(DATA)
        assert conn.close.call_args_list == [call(), call()]


@pytest.mark.parametrize("status", [307, 412, 500])
def test_no_redirect_or_retry(status: int) -> None:
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        conn.getresponse.return_value.__enter__.return_value.status = status
        with pytest.raises(OSError, match=f"HTTP {status}"):
            create(client())
        connect.assert_called_once()
        conn.close.assert_called_once()
        conn.send.assert_called_once_with(DATA)


@pytest.mark.parametrize("data", [DATA[:-1], DATA + b"x"])
def test_refuse_stream_length_change(data: bytes) -> None:
    with patch("http.client.HTTPSConnection") as connect:
        with pytest.raises(ValueError, match="invalid destination grant"):
            create(client(), data)
        connect.return_value.getresponse.assert_not_called()
        connect.return_value.close.assert_called_once()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (HOST, "elsewhere"),
        (KEY, "meta.json"),
        ("if-none-match", "other"),
        ("Expires=60", "Expires=901"),
        ("Expires=60", "Expires=0"),
        ("Expires=60", "Expires=60&acl=public"),
        ("Expires=60", "Expires=60&X-Amz-Expires=60"),
    ],
)
def test_grant_scope_rejected_before_connection(old: str, new: str) -> None:
    with patch("ssl.create_default_context"), patch("http.client.HTTPSConnection") as connect:
        dest = ScopedDestination(
            Path("fixture.pem"), lambda m, k, h: grant(m, k, h).replace(old, new), lambda: True
        )
        with pytest.raises(ValueError, match="invalid destination grant"):
            create(dest)
        connect.assert_not_called()


def test_lease_expires_while_awaiting_grant() -> None:
    healthy = Mock(side_effect=[True, False])
    with patch("ssl.create_default_context"), patch("http.client.HTTPSConnection") as connect:
        dest = ScopedDestination(Path("fixture.pem"), grant, healthy)
        with pytest.raises(RuntimeError, match="paused"):
            create(dest)
        connect.return_value.endheaders.assert_not_called()
        connect.return_value.close.assert_called_once()


def test_invalid_grant_details_do_not_escape() -> None:
    with patch("ssl.create_default_context"), patch("http.client.HTTPSConnection") as connect:
        issuer = Mock(side_effect=ValueError("synthetic sensitive URL"))
        dest = ScopedDestination(Path("fixture.pem"), issuer, lambda: True)
        with pytest.raises(ValueError, match=r"^invalid destination grant$") as failure:
            create(dest)
        assert failure.value.__suppress_context__
        connect.assert_not_called()


def test_get_rejects_redirect_without_consuming_body() -> None:
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 307
        with pytest.raises(OSError, match="HTTP 307"):
            client().get_object(Bucket=WORKSHOP_BUCKET, Key=KEY, IfMatch=TAG)
        response.read.assert_not_called()
        response.close.assert_called_once()
        conn.close.assert_called_once()
        connect.assert_called_once()


@pytest.mark.parametrize("tag", [None, "", "*", 'W/"weak"', '"first", "second"'])
def test_uncertain_put_rejects_missing_or_invalid_etag(tag: str | None) -> None:
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.getheader.side_effect = {"ETag": tag, "Content-Length": "0"}.get
        with pytest.raises(ValueError, match="uncertain destination PUT: invalid ETag"):
            create(client())
        conn.putheader.assert_any_call("content-length", str(len(DATA)))
        connect.assert_called_once()
        conn.send.assert_called_once_with(DATA)
        conn.close.assert_called_once()


@pytest.mark.parametrize(
    ("length", "encoding"),
    [
        (None, None),
        ("", None),
        ("0", None),
        ("-1", None),
        ("x", None),
        ("6, 6", None),
        ("6", "chunked"),
    ],
)
def test_invalid_framing_is_rejected_before_streaming(
    length: str | None, encoding: str | None
) -> None:
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.getheader.side_effect = {
            "ETag": TAG,
            "Content-Length": length,
            "Transfer-Encoding": encoding,
        }.get
        with pytest.raises(ValueError, match="missing or invalid destination Content-Length"):
            client().get_object(Bucket=WORKSHOP_BUCKET, Key=KEY, IfMatch=TAG)
        response.read.assert_not_called()
        response.close.assert_called_once()
        conn.close.assert_called_once()


def test_put_timeout_closes_socket_without_retry() -> None:
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        conn.getresponse.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            create(client())
        conn.close.assert_called_once()
        conn.send.assert_called_once_with(DATA)
        connect.assert_called_once()


def test_abandoned_get_releases_owned_connection() -> None:
    with patch("http.client.HTTPSConnection") as connect:
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.getheader.side_effect = {"ETag": TAG, "Content-Length": str(len(DATA))}.get
        result = client().get_object(Bucket=WORKSHOP_BUCKET, Key=KEY, IfMatch=TAG)
        conn.close.assert_not_called()
        del result
        gc.collect()
        response.close.assert_called_once()
        conn.close.assert_called_once()
