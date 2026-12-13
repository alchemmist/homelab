"""The Moscow-rehearsal marker tests pin every adopted control exactly.

One wire observation samples the blog control, both marker
paths and the closing blog control — four probes per full
cycle — and SAMPLE_TIMEOUT_SECONDS is the per-connection
deadline every sample passes to the transport.
"""

from pathlib import Path
from typing import cast

import pytest

from ci.quality import moscow_marker_adoption as m
from ci.quality import moscow_marker_wire as wire

FIXTURE_PEER = "10.43.1.23"
WIRE_CYCLE_CALLS = 4
SAMPLE_TIMEOUT_SECONDS = 5


def test_absence_stops_before_route_read() -> None:
    """Without the named child the observer stops before reading the route."""
    calls: list[tuple[object, ...]] = []
    assert m.observe("1" * 40, lambda *args: calls.append(args)) == "child-absent"
    assert calls == [("argocd", "application.argoproj.io")]


def test_off_is_a_revision_bound_control_plane_result_only() -> None:
    """The off verdict binds to the reviewed revision and the exact route spec."""
    rev = "a" * 40
    rows: list[dict[str, object]] = [
        {"group": g, "kind": k, "name": n, "namespace": m.NS, "status": "Synced"}
        for g, k, n in m.RESOURCES
    ]
    app: m.JsonObject = {
        "metadata": {"name": m.NAME, "namespace": "argocd"},
        "spec": {
            "project": "default",
            "source": {
                "repoURL": "https://github.com/alchemmist/homelab.git",
                "targetRevision": "main",
                "path": "deploy/moscow-ingress-canary",
            },
            "destination": {
                "namespace": m.NS,
                "server": "https://kubernetes.default.svc",
            },
            "syncPolicy": {"automated": {"prune": False, "selfHeal": True}},
        },
        "status": {
            "sync": {"revision": rev, "status": "Synced"},
            "health": {"status": "Healthy"},
            "resources": rows,
        },
    }
    route: m.JsonObject = {
        "metadata": {
            "namespace": m.NS,
            "name": m.NAME,
            "labels": {"homelab.alchemmist.xyz/moscow-rehearsal": "true"},
            "annotations": {"kubernetes.io/ingress.class": "traefik-moscow"},
        },
        "spec": {
            "entryPoints": ["web"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": m.OFF,
                    "services": [{"name": m.NAME, "port": 80}],
                }
            ],
        },
    }

    def read(ns: str, _kind: str) -> m.JsonObject | None:
        return app if ns == "argocd" else route

    assert m.observe(rev, read) == "off-control-plane-observed"
    m.object_row(app["metadata"])["name"] = "other"
    assert m.observe(rev, read) == "child-contract-mismatch"
    m.object_row(app["metadata"])["name"] = m.NAME
    assert m.observe("b" * 40, read) == "reconciliation-unconfirmed"
    m.object_row(m.object_rows(m.object_row(route["spec"])["routes"])[0])["match"] = m.OFF.split(
        " && !"
    )[0]
    assert m.observe(rev, read) == "route-not-reviewed-off-spec"
    m.object_row(m.object_rows(m.object_row(route["spec"])["routes"])[0])["match"] = m.OFF
    rows.pop()
    assert m.observe(rev, read) == "inventory-mismatch"


def test_backend_requires_live_service_and_pod_identity_not_reused_names() -> None:
    """The ready backend bound to its live marker Pod, not a reused name."""
    meta = {"namespace": m.NS, "name": m.NAME, "uid": "svc"}
    port = {"name": "http", "protocol": "TCP", "port": 18081}
    svc: m.JsonObject = {
        "metadata": meta,
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": m.NAME},
            "ports": [{**port, "port": 80, "targetPort": "http"}],
        },
    }
    owner: dict[str, object] = {
        "kind": "Service",
        "apiVersion": "v1",
        "name": m.NAME,
        "uid": "svc",
        "controller": True,
    }
    ref: dict[str, object] = {"kind": "Pod", "namespace": m.NS, "name": "marker", "uid": "pod"}
    e: dict[str, object] = {
        "targetRef": ref,
        "addresses": ["10.0.0.3"],
        "conditions": {"ready": True},
        "nodeName": "socrat-4",
    }
    slices: m.JsonObject = {
        "items": [
            {
                "metadata": {
                    "namespace": m.NS,
                    "labels": {"kubernetes.io/service-name": m.NAME},
                    "ownerReferences": [owner],
                },
                "endpoints": [e],
                "ports": [port],
            }
        ]
    }
    pod: m.JsonObject = {
        "metadata": {**ref, "labels": {"app": m.NAME}},
        "spec": {"nodeName": "socrat-4"},
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
            "podIP": "10.0.0.3",
        },
    }

    def seen() -> str | None:
        return m.backend_uid(svc, slices, {"items": [pod]})

    assert seen() == "pod"
    mutations: list[tuple[dict[str, object], str, object]] = [
        (owner, "uid", "old-service"),
        (ref, "uid", "old-pod"),
        (e, "addresses", ["10.0.0.4"]),
        (cast("dict[str, object]", e["conditions"]), "ready", False),
        (cast("dict[str, object]", pod["spec"]), "nodeName", "socrat-2"),
    ]
    for mapping, key, value in mutations:
        old = mapping[key]
        mapping[key] = value
        assert seen() is None
        mapping[key] = old
    slice_items = m.object_rows(slices["items"])
    slice_items.append(slice_items[0])
    assert seen() is None


def test_private_wire_needs_both_controls_and_exact_http_responses() -> None:
    """The wire verdict needs both marker responses and trusted blog controls."""
    sequence = [
        (wire.BLOG_STATUS, wire.TITLE),
        (wire.OFF_STATUS, b"404 page not found\n"),
        (wire.OFF_STATUS, b"404 page not found\n"),
        (wire.BLOG_STATUS, wire.TITLE),
    ]
    calls: list[tuple[object, ...]] = []

    def run(values: list[tuple[int, bytes]]) -> object:
        iterator = iter(values)

        def request(*args: object, **kwargs: object) -> tuple[int, bytes]:
            calls.append((*args, kwargs["tls"], kwargs["limit"]))
            return next(iterator)

        return wire.observe(request)

    assert run([sequence[0], (200, b"active"), sequence[2], (503, b"")]) == (
        "off-response-and-blog-control-unconfirmed"
    )
    calls.clear()
    assert run(sequence) == "private-off-responses-observed"
    assert calls == [
        (wire.BLOG, "/", True, wire.BLOG_LIMIT),
        (wire.MARKER, "/ingress-check", False, wire.MARKER_LIMIT),
        (wire.MARKER, "/ingress-check/", False, wire.MARKER_LIMIT),
        (wire.BLOG, "/", True, wire.BLOG_LIMIT),
    ]
    for index, value in enumerate(sequence):
        calls.clear()
        drift = sequence.copy()
        drift[index] = (value[0], b"different route")
        assert run(drift) != "private-off-responses-observed"
        if index in (1, 2):
            assert len(calls) == WIRE_CYCLE_CALLS
            assert calls[-1][0] == wire.BLOG


def test_blog_control_reads_real_tls_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The blog control reads one exact TLS identity response end to end."""
    import socket
    import ssl
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    from ci.quality import moscow_marker_wire as wire

    key, cert = tmp_path / "fixture.key", tmp_path / "fixture.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=" + wire.BLOG,
            "-addext",
            "subjectAltName=DNS:" + wire.BLOG,
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    client = ssl.create_default_context(cafile=str(cert))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    local, remote = socket.socketpair()
    local.settimeout(4)
    remote.settimeout(4)

    def respond() -> None:
        with (
            server.wrap_socket(remote, server_side=True) as conn,
            conn.makefile("rb") as stream,
        ):
            assert stream.readline() == b"GET / HTTP/1.1\r\n"
            assert stream.readline() == b"Host: www.alchemmist.xyz\r\n"
            assert stream.readline() == b"Accept-Encoding: identity\r\n"
            assert stream.readline() == b"Connection: close\r\n"
            assert stream.readline() == b"\r\n"
            reply_ok = (
                f"HTTP/1.1 {wire.BLOG_STATUS} OK\r\n"
                f"Content-Length: {len(wire.TITLE)}\r\n"
                "Connection: close\r\n\r\n"
            )
            conn.sendall(reply_ok.encode() + wire.TITLE)

    def connect(peer: tuple[str, int], timeout: float) -> socket.socket:
        assert peer == (FIXTURE_PEER, 443)
        assert timeout == SAMPLE_TIMEOUT_SECONDS
        return local

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(ssl, "create_default_context", lambda: client)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(respond)
        assert wire.sample(FIXTURE_PEER, wire.BLOG, "/", tls=True, limit=wire.BLOG_LIMIT) == (
            wire.BLOG_STATUS,
            wire.TITLE,
        )
        reply.result(timeout=SAMPLE_TIMEOUT_SECONDS)


def test_cli_distinguishes_invalid_shape_from_failed_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI separates invalid shapes from incomplete reads per verdict."""
    import sys

    monkeypatch.setattr(sys, "argv", ["observer", "a" * 40])
    outcomes: list[tuple[BaseException, str]] = [
        (KeyError("sync"), "observation-contract-invalid"),
        (TimeoutError(), "observation-incomplete"),
    ]
    for exception, verdict in outcomes:

        def fail(_revision: str, raised: BaseException = exception) -> None:
            raise raised

        monkeypatch.setattr(m, "observe", fail)
        assert m.main() == 1
        assert capsys.readouterr().out.strip() == verdict


def test_probe_total_deadline_interrupts_slow_progress() -> None:
    """A slow probe is interrupted by the process deadline in an unused timer."""
    import time

    import pytest

    from ci.quality import moscow_marker_wire as wire

    def slow() -> None:
        for _ in range(50):
            time.sleep(0.01)

    with pytest.raises(TimeoutError):
        wire.timed_observe(slow, 0.05)


def test_truncated_404_is_not_a_valid_off_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """A truncated 404 body is not a valid off response."""
    import socket

    import pytest

    from ci.quality import moscow_marker_wire as wire

    local, remote = socket.socketpair()
    with remote:
        remote.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 20\r\n\r\n404 page not found\n")
        remote.shutdown(socket.SHUT_WR)
        monkeypatch.setattr(socket, "create_connection", lambda *_args, sock=local, **_kwargs: sock)
        with pytest.raises(ValueError, match="incomplete"):
            wire.sample(
                FIXTURE_PEER, wire.MARKER, "/ingress-check", tls=False, limit=wire.MARKER_LIMIT
            )


def test_oversized_close_delimited_http_reply_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """One byte over the marker limit is rejected as oversized."""
    import socket

    import pytest

    from ci.quality import moscow_marker_wire as wire

    local, remote = socket.socketpair()
    with remote:
        remote.sendall(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n" + b"x" * 65)
        remote.shutdown(socket.SHUT_WR)
        monkeypatch.setattr(socket, "create_connection", lambda *_args, sock=local, **_kwargs: sock)
        with pytest.raises(ValueError, match="oversized"):
            wire.sample(
                FIXTURE_PEER, wire.MARKER, "/ingress-check", tls=False, limit=wire.MARKER_LIMIT
            )


def test_marker_wire_requires_unambiguous_complete_framing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only one exact single-valued framing of the 404 body is accepted."""
    import socket

    import pytest

    from ci.quality import moscow_marker_wire as wire

    cases: list[tuple[bytes, bytes, bool]] = [
        (b"Content-Length: 19", wire.DEFAULT_404, True),
        (b"Content-Length: 19\r\nContent-Length: 19", wire.DEFAULT_404, False),
        (b"Connection: close", wire.DEFAULT_404, False),
        (
            b"Transfer-Encoding: chunked",
            b"13\r\n" + wire.DEFAULT_404 + b"\r\n0\r\n",
            False,
        ),
    ]
    for headers, payload, accepted in cases:
        local, remote = socket.socketpair()
        with remote:
            remote.sendall(b"HTTP/1.1 404 Not Found\r\n" + headers + b"\r\n\r\n" + payload)
            remote.shutdown(socket.SHUT_WR)
            monkeypatch.setattr(
                socket, "create_connection", lambda *_args, sock=local, **_kwargs: sock
            )
            if accepted:
                assert wire.sample(
                    FIXTURE_PEER, wire.MARKER, "/ingress-check", tls=False, limit=wire.MARKER_LIMIT
                ) == (
                    wire.OFF_STATUS,
                    wire.DEFAULT_404,
                )
            else:
                with pytest.raises(ValueError, match="framing"):
                    wire.sample(
                        FIXTURE_PEER,
                        wire.MARKER,
                        "/ingress-check",
                        tls=False,
                        limit=wire.MARKER_LIMIT,
                    )


def test_verified_cycle_uses_one_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never re-resolve between the TLS controls and the private HTTP requests."""
    from unittest.mock import Mock

    dns = Mock(return_value=[(2, 1, 6, "", (FIXTURE_PEER, 443))])
    sample = Mock(
        side_effect=[
            (200, wire.TITLE),
            (404, wire.DEFAULT_404),
            (404, wire.DEFAULT_404),
            (200, wire.TITLE),
        ]
    )
    monkeypatch.setattr(wire.socket, "getaddrinfo", dns)
    monkeypatch.setattr(wire, "sample", sample)
    assert wire.verified_cycle(FIXTURE_PEER) == "private-off-responses-observed"
    dns.assert_called_once_with(
        "traefik-moscow.traefik-moscow.svc.cluster.local.", 443, type=wire.socket.SOCK_STREAM
    )
    assert [c.args[0] for c in sample.call_args_list] == [FIXTURE_PEER] * WIRE_CYCLE_CALLS


@pytest.mark.parametrize(
    "answers", [[], ["10.43.1.24"], [FIXTURE_PEER, "::1"], [FIXTURE_PEER, "192.0.2.1"]]
)
def test_mismatch_never_dials(answers: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A supplied ClusterIP is never a fallback when DNS disagrees."""
    from unittest.mock import Mock

    dns = Mock(return_value=[(2, 1, 6, "", (ip, 443)) for ip in answers])
    dial = Mock()
    monkeypatch.setattr(wire.socket, "getaddrinfo", dns)
    monkeypatch.setattr(wire.socket, "create_connection", dial)
    with pytest.raises(ValueError, match="DNS answer"):
        wire.verified_cycle(FIXTURE_PEER)
    dns.side_effect = wire.socket.gaierror()
    with pytest.raises(OSError):
        wire.verified_cycle(FIXTURE_PEER)
    with pytest.raises(ValueError, match="private Service"):
        wire.verified_cycle("192.0.2.1")
    dial.assert_not_called()
