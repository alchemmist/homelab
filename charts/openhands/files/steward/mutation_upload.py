"""Local-only socket for fixed Monori report keys; no HTTP listener or root access."""

import json
import os
import re
import socket
import subprocess
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024
SOCKET = Path("/spool/upload.sock")


def serve(client: socket.socket) -> None:
    """Accept only bounded report payloads; sign requests for the internal S3 endpoint."""
    client.settimeout(45)
    with client.makefile("rb") as stream:
        key = stream.readline(180).decode().strip()
        if not re.fullmatch(
            r"(?:test851|[0-9]{8}-[a-f0-9]{40})/(?:(?:back|front)\.(?:json|html)|(?:heartbeat|summary)\.json)",
            key,
        ):
            msg = "key"
            raise ValueError(msg)
        data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            msg = "size"
            raise ValueError(msg)
        user, password = json.loads(Path("/auth/writer").read_text())
        args = [
            "curl",
            "-fsS",
            "--max-time",
            "40",
            "--aws-sigv4",
            "aws:amz:us-east-1:s3",
            "--config",
            "-",
        ]
        if data:
            Path("/tmp/report").write_bytes(data)
            mime = "text/html; charset=utf-8" if key.endswith(".html") else "application/json"
            args += ["-T", "/tmp/report", "-H", "Content-Type: " + mime]
        else:
            args += ["-X", "DELETE"]
        subprocess.run(
            [
                *args,
                "http://rustfs.rustfs.svc.cluster.local:9000/public/monori/mutation/" + key,
            ],
            input=f'user = "{user}:{password}"\n'.encode(),
            check=True,
            stdout=subprocess.DEVNULL,
        )
        client.sendall(b"ok")


if __name__ == "__main__":
    os.umask(0o077)
    SOCKET.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(SOCKET))
        server.listen(2)
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    serve(conn)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    print(type(exc).__name__, flush=True)
