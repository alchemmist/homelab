"""Loopback TLS-only sink: accepts one synthetic Monori-shaped request, never issues tokens."""

import base64
import http.server
import socketserver
import ssl
from urllib.parse import parse_qs


class Sink(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        expected = (
            "Basic " + base64.b64encode(b"fixture-client:fixture-secret").decode()
        )
        accepted = (
            self.path == "/application/o/token/"
            and self.headers.get("Host") == "auth.socrat.alchemmist.xyz"
            and self.headers.get("Authorization") == expected
            and self.headers.get("X-Forwarded-Proto") == "https"
            and not self.headers.get("Cookie")
            and self.headers.get_content_type() == "application/x-www-form-urlencoded"
            and 0 < length < 512
            and parse_qs(self.rfile.read(length).decode())
            == {
                "grant_type": ["authorization_code"],
                "code": ["fixture-code"],
                "code_verifier": ["fixture-verifier"],
                "redirect_uri": ["https://monori.alchemmist.xyz/oidc/callback"],
            }
        )
        self.send_response(400 if accepted else 403)
        self.end_headers()
        self.wfile.write(
            b'{"error":"fixture_invalid_grant"}' if accepted else b"fixture-rejected"
        )


# TCPServer binds the literal loopback address without HTTPServer.server_bind
# attempting a reverse DNS lookup in the intentionally egress-denied Pod.
with socketserver.TCPServer(("127.0.0.1", 9443), Sink) as server:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/upstream/tls.crt", "/upstream/tls.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
