"""Bounded regional passthrough for local plus at most one exact remote WG source."""

import argparse
import socketserver
import subprocess
import time
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    import socket

HOME = "10.250.0.1"
MOSCOW = "10.250.0.40"
BIND_PORT = 16443
SOCAT_ACTIVITY_TIMEOUT_SECONDS = 6
SOCAT_CONNECT_TIMEOUT_SECONDS = 2
SOCAT_RUN_TIMEOUT_SECONDS = 8
POLL_TIMEOUT_SECONDS = 0.5
TRIAL_WINDOW_SECONDS = 22
READY_BANNER = "bound"


class Relay(socketserver.BaseRequestHandler):
    """Bounded relay handing the verified socket straight to socat."""

    @override
    def handle(self) -> None:
        """Never terminate client TLS or use a client-supplied upstream."""
        subprocess.run(
            [
                "socat",
                "-T",
                str(SOCAT_ACTIVITY_TIMEOUT_SECONDS),
                "STDIO",
                f"TCP4:{HOME}:6443,connect-timeout={SOCAT_CONNECT_TIMEOUT_SECONDS}",
            ],
            stdin=self.request,
            stdout=self.request,
            stderr=subprocess.DEVNULL,
            timeout=SOCAT_RUN_TIMEOUT_SECONDS,
            check=False,
        )


class Trial(socketserver.ThreadingTCPServer):
    """Server admitting only the reviewed exact WG witness sources."""

    allow_reuse_address = True
    daemon_threads = True
    sources: set[str]

    @override
    def verify_request(
        self, _request: "socket.socket | tuple[bytes, socket.socket]", address: "tuple[str, int]"
    ) -> bool:
        """Admit only peer addresses inside the reviewed witness source set."""
        return address[0] in self.sources


def main() -> None:
    """Serve the bounded passthrough until the trial window closes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--moscow", action="store_true")
    parser.add_argument("--bind-site", choices=("home", "moscow"), default="home")
    args = parser.parse_args()
    local = HOME if args.bind_site == "home" else MOSCOW
    with Trial((local, BIND_PORT), Relay) as server:
        server.sources = {HOME, MOSCOW} if args.moscow else {local}
        server.timeout = POLL_TIMEOUT_SECONDS
        print(READY_BANNER, flush=True)
        end = time.monotonic() + TRIAL_WINDOW_SECONDS
        while time.monotonic() < end:
            server.handle_request()


if __name__ == "__main__":
    main()
