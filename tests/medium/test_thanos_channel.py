"""Exercise the grant channel with ephemeral loopback TLS identities."""

import hashlib
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

from scripts.thanos_migration.channel import Peer, RemoteGrant, serve_one
from scripts.thanos_migration.grants import Approval, BatchIssuer
from scripts.thanos_migration.readback import ENDPOINT
from scripts.thanos_migration.source import WORKSHOP_BUCKET

KEY = "01M9841ZC2K9EPK1WHACK9WMPX/index"
HEADERS = {"if-match": '"candidate"'}
HOST = "127.0.0.1"


def identity(root: Path, name: str) -> tuple[Path, Path, str]:
    cert, key = root / f"{name}.crt", root / f"{name}.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            f"/CN={name}",
            "-addext",
            f"subjectAltName=IP:{HOST}",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key, hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()


def peers(root: Path) -> tuple[Peer, Peer]:
    server_cert, server_key, server_pin = identity(root, "issuer")
    client_cert, client_key, client_pin = identity(root, "worker")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.verify_mode = ssl.CERT_REQUIRED
    server.load_cert_chain(server_cert, server_key)
    server.load_verify_locations(client_cert)
    client = ssl.create_default_context(cafile=str(server_cert))
    client.load_cert_chain(client_cert, client_key)
    return Peer("batch", server, client_pin), Peer("batch", client, server_pin)


def grant(ttl: int = 10) -> str:
    query = urlencode(
        {
            "X-Amz-Date": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-SignedHeaders": "host;if-match",
            "X-Amz-Credential": "synthetic",
            "X-Amz-Signature": "b" * 64,
            "X-Amz-Expires": ttl,
        }
    )
    return f"{ENDPOINT}/{WORKSHOP_BUCKET}/{KEY}?{query}"


def serve(listener: socket.socket, worker: Peer, issue: Mock) -> bool:
    connection, _ = listener.accept()
    return serve_one(connection, worker, issue)


@pytest.mark.parametrize("case", ["success", "worker-pin", "issuer-pin", "run", "lease", "ttl"])
def test_private_grant_exchange(tmp_path: Path, case: str) -> None:
    worker, issuer = peers(tmp_path)
    if case == "worker-pin":
        worker = Peer("batch", worker.tls, "0" * 64)
    if case == "issuer-pin":
        issuer = Peer("batch", issuer.tls, "0" * 64)
    if case == "run":
        issuer = Peer("other", issuer.tls, issuer.fingerprint)
    signer = Mock()
    signer.meta.endpoint_url = ENDPOINT
    signer.generate_presigned_url.return_value = grant()
    approval = Approval(3, '"source"', hashlib.sha256(b"abc").hexdigest())
    issue = Mock(
        wraps=BatchIssuer(
            signer,
            {KEY: approval},
            lambda: case != "lease",
            Mock(return_value=((3, '"source"'), (3, '"candidate"'))),
        )
    )
    if case == "ttl":
        issue.return_value = grant(60)
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind((HOST, 0))
        listener.settimeout(6)
        listener.listen(1)
        request = RemoteGrant(issuer, HOST, listener.getsockname()[1])
        outcome = pool.submit(serve, listener, worker, issue)
        if case == "success":
            assert request("GET", KEY, HEADERS) == signer.generate_presigned_url.return_value
            issue.assert_called_once_with("GET", KEY, HEADERS)
        else:
            with pytest.raises(ValueError, match=r"^invalid destination grant$"):
                request("GET", KEY, HEADERS)
            signer.generate_presigned_url.assert_not_called()
        assert outcome.result(timeout=7) is (case in {"success", "ttl"})


@pytest.mark.parametrize(
    "frame", [b"", b"\x00\x00\x20\x01", b"\x00\x00\x00\x04[]", b"\x00\x00\x00\x02{}"]
)
def test_invalid_frames_never_reach_issuer(tmp_path: Path, frame: bytes) -> None:
    worker, issuer = peers(tmp_path)
    issue = Mock()
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind((HOST, 0))
        listener.settimeout(6)
        listener.listen(1)
        outcome = pool.submit(serve, listener, worker, issue)
        with (
            socket.create_connection(listener.getsockname(), timeout=5) as sock,
            issuer.tls.wrap_socket(sock, server_hostname=HOST) as stream,
        ):
            stream.sendall(frame)
        assert not outcome.result(timeout=7)
        issue.assert_not_called()


def test_peer_requires_certificate_verification() -> None:
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with pytest.raises(ValueError, match="denied"):
        Peer("batch", tls, "0" * 64)
