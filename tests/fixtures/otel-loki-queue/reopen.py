"""Loopback-only 0.164 queue reopen trial; no external endpoint or live storage."""

import collections
import gzip
import http.server
import json
import pathlib
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

import yaml

BINARY = "/usr/local/lib/homelab-otel/otelcol-contrib"
OVERLAY = pathlib.Path(__file__).with_name("batching-overlay.yaml")


def trial(before, after):
    seen = []
    allow = threading.Event()
    rejected = threading.Event()

    class Sink(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = gzip.decompress(self.rfile.read(int(self.headers["Content-Length"])))
            if allow.is_set():
                seen.extend(int(n) for n in re.findall(rb"fixtureID(\d{4})END", body))
                self.send_response(200)
            else:
                rejected.set()
                self.send_response(503)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, *args):
            pass

    sink = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(dir="/var/tmp") as root:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            for i, batch in enumerate((before, after)):
                q = dict(
                    storage="file_storage",
                    sizer="bytes",
                    queue_size=1048576,
                    num_consumers=2,
                    block_on_overflow=True,
                )
                if batch:
                    q.update(
                        yaml.safe_load(OVERLAY.read_text())["exporters"][
                            "otlp_http/loki"
                        ]["sending_queue"]
                    )
                cfg = {
                    "extensions": {
                        "file_storage": {
                            "directory": root + "/queue",
                            "create_directory": True,
                            "fsync": True,
                        }
                    },
                    "receivers": {
                        "otlp": {
                            "protocols": {"http": {"endpoint": f"127.0.0.1:{port}"}}
                        }
                    },
                    "exporters": {
                        "otlp_http/loki": {
                            "endpoint": f"http://127.0.0.1:{sink.server_port}",
                            "compression": "gzip",
                            "sending_queue": q,
                            "retry_on_failure": {
                                "enabled": True,
                                "max_elapsed_time": "0s",
                            },
                        }
                    },
                    "service": {
                        "extensions": ["file_storage"],
                        "telemetry": {"metrics": {"level": "none"}},
                        "pipelines": {
                            "logs": {
                                "receivers": ["otlp"],
                                "exporters": ["otlp_http/loki"],
                            }
                        },
                    },
                }
                path = pathlib.Path(root) / "config.yaml"
                path.write_text(json.dumps(cfg))
                p = subprocess.Popen(
                    [BINARY, "--config=" + str(path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    for _ in range(100):
                        try:
                            socket.create_connection(("127.0.0.1", port), 0.1).close()
                            break
                        except OSError:
                            assert p.poll() is None
                            time.sleep(0.05)
                    else:
                        raise RuntimeError("receiver unavailable")
                    if i == 0:
                        op = urllib.request.build_opener(
                            urllib.request.ProxyHandler({})
                        )
                        for n in range(128):
                            data = json.dumps(
                                {
                                    "resourceLogs": [
                                        {
                                            "scopeLogs": [
                                                {
                                                    "logRecords": [
                                                        {
                                                            "body": {
                                                                "stringValue": f"fixtureID{n:04d}END"
                                                            }
                                                        }
                                                    ]
                                                }
                                            ]
                                        }
                                    ]
                                }
                            ).encode()
                            with op.open(
                                urllib.request.Request(
                                    f"http://127.0.0.1:{port}/v1/logs",
                                    data,
                                    {"Content-Type": "application/json"},
                                ),
                                timeout=4,
                            ) as r:
                                assert r.status == 200
                        assert rejected.wait(3) and not seen
                    else:
                        allow.set()
                        deadline = time.monotonic() + 15
                        while len(seen) < 128 and time.monotonic() < deadline:
                            time.sleep(0.05)
                    p.terminate()
                    assert p.wait(12) == 0
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.wait()
        counts = collections.Counter(seen)
        print(
            "batch",
            before,
            "->",
            after,
            "acked",
            128,
            "unique",
            len(counts),
            "missing",
            len(set(range(128)) - counts.keys()),
            "duplicates",
            sum(counts.values()) - len(counts),
            flush=True,
        )
        return counts == collections.Counter(range(128))
    finally:
        sink.shutdown()
        sink.server_close()


if __name__ == "__main__":
    outcomes = [trial(False, True), trial(True, False)]
    raise SystemExit(0 if all(outcomes) else 1)
