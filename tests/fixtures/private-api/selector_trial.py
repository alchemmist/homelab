"""Exercise the candidate selector against three loopback TLS services."""

import csv
import http.client
import io
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAMES = ("Home", "Moscow", "NL")
READY = dict.fromkeys(NAMES, True)


class Handler(BaseHTTPRequestHandler):
    """Keep TCP and TLS available while changing readiness independently."""

    def do_GET(self):
        name = NAMES[self.server.server_port - 18000]
        ok = self.path == "/readyz" and READY[name]
        self.send_response(200 if ok else 503)
        self.end_headers()
        self.wfile.write(name.encode())

    def log_message(self, *_):
        pass


def stats():
    with socket.create_connection(("127.0.0.1", 17999), 2) as sock:
        sock.sendall(b"show stat\n")
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile() as stream:
            rows = csv.DictReader(io.StringIO(stream.read().lstrip("# ")))
            return {r["svname"]: r for r in rows if r["svname"] in READY}


def main():
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile="/trial/cert")
    server.verify_mode = ssl.CERT_REQUIRED
    server.load_cert_chain("/trial/cert", "/trial/key")
    for i in range(3):
        httpd = ThreadingHTTPServer(("127.0.0.1", 18000 + i), Handler)
        httpd.socket = server.wrap_socket(httpd.socket, server_side=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    client = ssl.create_default_context(cafile="/trial/cert")
    client.load_cert_chain("/trial/cert", "/trial/key")
    for home, moscow, expected in [(1, 1, "Home"), (0, 1, "Moscow"), (0, 0, "NL"),
                                   (0, 1, "Moscow"), (1, 1, "Home")]:
        READY.update(Home=home, Moscow=moscow)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            before = stats()
            if all(before[n]["status"] == ("UP" if READY[n] else "DOWN") and
                   before[n]["check_code"] == ("200" if READY[n] else "503") for n in NAMES):
                break
            time.sleep(.25)
        else:
            raise RuntimeError("health transition timed out")
        with socket.create_connection(("127.0.0.1", 17443), 3) as raw:
            with client.wrap_socket(raw, server_hostname="kubernetes.default.svc") as conn:
                conn.sendall(b"GET /readyz HTTP/1.1\r\nHost: kubernetes.default.svc\r\nConnection: close\r\n\r\n")
                response = http.client.HTTPResponse(conn)
                response.begin()
                assert response.status == 200 and response.read().decode() == expected
        after = stats()
        delta = [int(after[n]["stot"]) - int(before[n]["stot"]) for n in NAMES]
        assert delta == [int(n == expected) for n in NAMES], delta
        print(expected, delta, flush=True)


if __name__ == "__main__":
    main()
