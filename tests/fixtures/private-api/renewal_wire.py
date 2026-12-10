"""Loopback-only wire fixture, not a general DNS resolver or deployable authority."""

import socket
import socketserver
import struct
import threading
from contextlib import ExitStack, contextmanager

from tools.private_api_dns.shadow import NAME, SITES

QNAME = b"".join(bytes([len(x)]) + x.encode() for x in NAME.split(".")) + b"\x00"
QUESTION = QNAME + b"\x00\x01\x00\x01"


def answer(query, lease):
    if lease is None or len(query) != 12 + len(QUESTION) or query[12:] != QUESTION:
        return None
    ident, flags, qd, an, ns, ar = struct.unpack("!6H", query[:12])
    if flags & ~0x0120 or (qd, an, ns, ar) != (1, 0, 0, 0):
        return None
    return (
        struct.pack("!6H", ident, 0x8400 | (flags & 0x0100), 1, 1, 0, 0)
        + QUESTION
        + b"\xc0\x0c"
        + struct.pack("!HHIH", 1, 1, 0, 4)
        + socket.inet_aton(SITES[lease.site])
    )


@contextmanager
def listener(current):
    class UDP(socketserver.BaseRequestHandler):
        def handle(self):
            query, sock = self.request
            reply = answer(query, current())
            if reply:
                sock.sendto(reply, self.client_address)

    class TCP(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(1)
            try:
                prefix = self.rfile.read(2)
                if len(prefix) != 2:
                    return
                (n,) = struct.unpack("!H", prefix)
                if n != 12 + len(QUESTION):
                    return
                reply = answer(self.rfile.read(n), current())
                if reply:
                    self.wfile.write(struct.pack("!H", len(reply)) + reply)
            except OSError:
                return

    with ExitStack() as stack:
        tcp = stack.enter_context(socketserver.TCPServer(("127.0.0.1", 0), TCP))
        port = tcp.server_address[1]
        udp = stack.enter_context(socketserver.UDPServer(("127.0.0.1", port), UDP))
        for server in (tcp, udp):
            thread = threading.Thread(
                target=server.serve_forever, args=(0.1,), daemon=True
            )
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
        yield port
