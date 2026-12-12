"""Exercise libc resolution while a pod-local synthetic A responder stops and starts."""

import socket
import struct
import sys
import threading

NAMES = {"auth.example.test": "192.0.2.20", "other.example.test": "192.0.2.11"}


def serve(sock: socket.socket) -> None:
    """Answer the two synthetic A queries using the bound socket."""
    with sock:
        for _ in NAMES:
            packet, peer = sock.recvfrom(512)
            pos = 12
            labels = []
            while packet[pos]:
                size = packet[pos]
                labels.append(packet[pos + 1 : pos + 1 + size].decode())
                pos += size + 1
            name = ".".join(labels)
            question = packet[12 : pos + 5]
            header = packet[:2] + struct.pack("!5H", 0x8180, 1, 1, 0, 0)
            answer = struct.pack("!HHHIH", 0xC00C, 1, 1, 0, 4)
            sock.sendto(header + question + answer + socket.inet_aton(NAMES[name]), peer)


def healthy() -> None:
    """Resolve both names while the UDP responder is available."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 53))
    sock.settimeout(8)
    worker = threading.Thread(target=serve, args=(sock,))
    worker.start()
    for name, address in NAMES.items():
        assert socket.gethostbyname(name + ".") == address
    worker.join()


if __name__ == "__main__":
    healthy()
    for name in NAMES:
        try:
            socket.gethostbyname(name + ".")
        except socket.gaierror as err:
            if err.errno != socket.EAI_AGAIN:
                raise
        else:
            message = "resolution unexpectedly survived resolver loss"
            raise AssertionError(message)
    healthy()
    sys.stdout.write("two names: available, temporary failure, restored\n")
