"""Bounded regional passthrough for local plus at most one exact remote WG source."""

import argparse
import socketserver
import subprocess
import time

HOME = "10.250.0.1"
MOSCOW = "10.250.0.40"


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        # Never terminate client TLS or use a client-supplied upstream.
        subprocess.run(
            ["socat", "-T", "6", "STDIO", f"TCP4:{HOME}:6443,connect-timeout=2"],
            stdin=self.request,
            stdout=self.request,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )


class Trial(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def verify_request(self, request, address):
        return address[0] in self.sources


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--moscow", action="store_true")
    parser.add_argument("--bind-site", choices=("home", "moscow"), default="home")
    args = parser.parse_args()
    local = HOME if args.bind_site == "home" else MOSCOW
    with Trial((local, 16443), Relay) as server:
        server.sources = {HOME, MOSCOW} if args.moscow else {local}
        server.timeout = 0.5
        print("bound", flush=True)
        end = time.monotonic() + 22
        while time.monotonic() < end:
            server.handle_request()
