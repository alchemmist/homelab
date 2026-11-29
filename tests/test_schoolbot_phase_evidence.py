"""Offline discrimination of backend content from transport failures."""
import io

import pytest

from ci.quality import schoolbot_phase_probe as probe


@pytest.mark.parametrize("body", [b"not-json", b'{"ok":false,"ok":true}', b'{"ok":true}'])
def test_backend_content_is_not_a_transport_failure(monkeypatch, body):
    class Sock:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def settimeout(self, _timeout):
            pass

        def connect(self, _dest):
            pass

        def sendall(self, _request):
            pass

        def makefile(self, *_args):
            return io.BytesIO(
                b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode() + b"\r\n\r\n" + body
            )

    monkeypatch.setattr(probe.socket, "socket", lambda *_args: Sock())
    result = probe.sample("numeric", "10.43.0.1")
    assert result["outcome"] == ("healthy" if body == b'{"ok":true}' else "invalid-health")
    assert "body_ms" in result
    assert "dns_ms" not in result
