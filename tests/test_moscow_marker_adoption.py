from ci.quality import moscow_marker_adoption as m


def test_absence_stops_before_route_read():
    calls = []
    assert m.observe("1" * 40, lambda *args: calls.append(args)) == "child-absent"
    assert calls == [("argocd", "application.argoproj.io")]


def test_off_is_a_revision_bound_control_plane_result_only():
    rev = "a" * 40
    rows = [
        dict(group=g, kind=k, name=n, namespace=m.NS, status="Synced")
        for g, k, n in m.RESOURCES
    ]
    app = {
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
    route = {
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

    def read(ns, kind):
        return app if ns == "argocd" else route

    assert m.observe(rev, read) == "off-control-plane-observed"
    app["metadata"]["name"] = "other"
    assert m.observe(rev, read) == "child-contract-mismatch"
    app["metadata"]["name"] = m.NAME
    assert m.observe("b" * 40, read) == "reconciliation-unconfirmed"
    route["spec"]["routes"][0]["match"] = m.OFF.split(" && !")[0]
    assert m.observe(rev, read) == "route-not-reviewed-off-spec"
    route["spec"]["routes"][0]["match"] = m.OFF
    rows.pop()
    assert m.observe(rev, read) == "inventory-mismatch"


def test_backend_requires_live_service_and_pod_identity_not_reused_names():
    meta = {"namespace": m.NS, "name": m.NAME, "uid": "svc"}
    port = {"name": "http", "protocol": "TCP", "port": 18081}
    svc = {
        "metadata": meta,
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": m.NAME},
            "ports": [{**port, "port": 80, "targetPort": "http"}],
        },
    }
    owner = {
        "kind": "Service",
        "apiVersion": "v1",
        "name": m.NAME,
        "uid": "svc",
        "controller": True,
    }
    ref = {"kind": "Pod", "namespace": m.NS, "name": "marker", "uid": "pod"}
    e = {
        "targetRef": ref,
        "addresses": ["10.0.0.3"],
        "conditions": {"ready": True},
        "nodeName": "socrat-4",
    }
    slices = {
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
    pod = {
        "metadata": {**ref, "labels": {"app": m.NAME}},
        "spec": {"nodeName": "socrat-4"},
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
            "podIP": "10.0.0.3",
        },
    }

    def seen():
        return m.backend_uid(svc, slices, {"items": [pod]})

    assert seen() == "pod"
    for mapping, key, value in [
        (owner, "uid", "old-service"),
        (ref, "uid", "old-pod"),
        (e, "addresses", ["10.0.0.4"]),
        (e["conditions"], "ready", False),
        (pod["spec"], "nodeName", "socrat-2"),
    ]:
        old = mapping[key]
        mapping[key] = value
        assert seen() is None
        mapping[key] = old
    slices["items"].append(slices["items"][0])
    assert seen() is None


def test_private_wire_needs_both_controls_and_exact_http_responses():
    from ci.quality import moscow_marker_wire as wire

    sequence = [
        (200, wire.TITLE),
        (404, b"404 page not found\n"),
        (404, b"404 page not found\n"),
        (200, wire.TITLE),
    ]
    calls = []

    def run(values):
        iterator = iter(values)

        def request(*args):
            calls.append(args)
            return next(iterator)

        return wire.observe(request)

    assert run([sequence[0], (200, b"active"), sequence[2], (503, b"")]) == (
        "off-response-and-blog-control-unconfirmed"
    )
    calls.clear()
    assert run(sequence) == "private-off-responses-observed"
    assert calls == [
        (wire.BLOG, "/", True, 262144),
        (wire.MARKER, "/ingress-check", False, 64),
        (wire.MARKER, "/ingress-check/", False, 64),
        (wire.BLOG, "/", True, 262144),
    ]
    for index, value in enumerate(sequence):
        calls.clear()
        drift = sequence.copy()
        drift[index] = (value[0], b"different route")
        assert run(drift) != "private-off-responses-observed"
        if index in (1, 2):
            assert len(calls) == 4 and calls[-1][0] == wire.BLOG


def test_blog_control_reads_real_tls_response(monkeypatch, tmp_path):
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

    def respond():
        with (
            server.wrap_socket(remote, server_side=True) as conn,
            conn.makefile("rb") as stream,
        ):
            assert stream.readline() == b"GET / HTTP/1.1\r\n"
            assert stream.readline() == b"Host: www.alchemmist.xyz\r\n"
            assert stream.readline() == b"Accept-Encoding: identity\r\n"
            assert stream.readline() == b"Connection: close\r\n"
            assert stream.readline() == b"\r\n"
            conn.sendall(
                f"HTTP/1.1 200 OK\r\nContent-Length: {len(wire.TITLE)}\r\nConnection: close\r\n\r\n".encode()
                + wire.TITLE
            )

    def connect(peer, timeout):
        assert peer == (wire.PEER, 443) and timeout == 5
        return local

    monkeypatch.setattr(wire.socket, "create_connection", connect)
    monkeypatch.setattr(wire.ssl, "create_default_context", lambda: client)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(respond)
        assert wire.sample(wire.BLOG, "/", True, 262144) == (200, wire.TITLE)
        reply.result(timeout=5)


def test_cli_distinguishes_invalid_shape_from_failed_read(monkeypatch, capsys):
    import sys

    monkeypatch.setattr(sys, "argv", ["observer", "a" * 40])
    for exception, verdict in [
        (KeyError("sync"), "observation-contract-invalid"),
        (TimeoutError(), "observation-incomplete"),
    ]:

        def fail(_revision):
            raise exception

        monkeypatch.setattr(m, "observe", fail)
        assert m.main() == 1
        assert capsys.readouterr().out.strip() == verdict


def test_probe_total_deadline_interrupts_slow_progress():
    import time

    import pytest

    from ci.quality import moscow_marker_wire as wire

    def slow():
        for _ in range(50):
            time.sleep(0.01)

    with pytest.raises(TimeoutError):
        wire.timed_observe(slow, 0.05)


def test_truncated_404_is_not_a_valid_off_response(monkeypatch):
    import socket

    import pytest

    from ci.quality import moscow_marker_wire as wire

    local, remote = socket.socketpair()
    with remote:
        remote.sendall(
            b"HTTP/1.1 404 Not Found\r\nContent-Length: 20\r\n\r\n404 page not found\n"
        )
        remote.shutdown(socket.SHUT_WR)
        monkeypatch.setattr(
            wire.socket, "create_connection", lambda *args, **kwargs: local
        )
        with pytest.raises(ValueError, match="incomplete"):
            wire.sample(wire.MARKER, "/ingress-check", False, 64)


def test_oversized_close_delimited_http_reply_rejected(monkeypatch):
    import socket

    import pytest

    from ci.quality import moscow_marker_wire as wire

    local, remote = socket.socketpair()
    with remote:
        remote.sendall(
            b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n" + b"x" * 65
        )
        remote.shutdown(socket.SHUT_WR)
        monkeypatch.setattr(
            wire.socket, "create_connection", lambda *args, **kwargs: local
        )
        with pytest.raises(ValueError, match="oversized"):
            wire.sample(wire.MARKER, "/ingress-check", False, 64)


def test_marker_wire_requires_unambiguous_complete_framing(monkeypatch):
    import socket

    import pytest

    from ci.quality import moscow_marker_wire as wire

    for headers, payload, accepted in [
        (b"Content-Length: 19", wire.DEFAULT_404, True),
        (b"Content-Length: 19\r\nContent-Length: 19", wire.DEFAULT_404, False),
        (b"Connection: close", wire.DEFAULT_404, False),
        (
            b"Transfer-Encoding: chunked",
            b"13\r\n" + wire.DEFAULT_404 + b"\r\n0\r\n",
            False,
        ),
    ]:
        local, remote = socket.socketpair()
        with remote:
            remote.sendall(
                b"HTTP/1.1 404 Not Found\r\n" + headers + b"\r\n\r\n" + payload
            )
            remote.shutdown(socket.SHUT_WR)
            monkeypatch.setattr(
                wire.socket, "create_connection", lambda *args, **kwargs: local
            )
            if accepted:
                assert wire.sample(wire.MARKER, "/ingress-check", False, 64) == (
                    404,
                    wire.DEFAULT_404,
                )
            else:
                with pytest.raises(ValueError, match="framing"):
                    wire.sample(wire.MARKER, "/ingress-check", False, 64)
