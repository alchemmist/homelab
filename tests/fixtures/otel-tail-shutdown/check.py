"""Loopback SIGTERM trial; never uses a production queue, receiver or exporter."""

import argparse
import http.server
import json
import pathlib
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

import yaml


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("template", type=pathlib.Path)
    parser.add_argument(
        "--late-error",
        action="store_true",
        help="Only the post-restart child has ERROR status",
    )
    parser.add_argument(
        "--uninterrupted",
        action="store_true",
        help="Control: send both spans to one sampler process",
    )
    args = parser.parse_args()
    template = yaml.safe_load(args.template.read_text())
    seen = []

    class Sink(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.extend(
                span["name"]
                for r in doc["resourceSpans"]
                for g in r["scopeSpans"]
                for span in g["spans"]
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

    with (
        http.server.HTTPServer(("127.0.0.1", 0), Sink) as sink,
        tempfile.TemporaryDirectory() as tmp,
    ):
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cfg = {
            "extensions": {"file_storage": {"directory": tmp, "fsync": True}},
            "receivers": {
                "otlp": {"protocols": {"http": {"endpoint": f"127.0.0.1:{port}"}}}
            },
            "processors": {
                k: template["processors"][k] for k in ("tail_sampling", "batch")
            },
            "exporters": {
                "otlp_http": {
                    "endpoint": f"http://127.0.0.1:{sink.server_port}",
                    "encoding": "json",
                    "compression": "none",
                    "sending_queue": {"storage": "file_storage"},
                }
            },
            "service": {
                "extensions": ["file_storage"],
                "telemetry": {"metrics": {"level": "none"}},
                "pipelines": {
                    "traces": {
                        "receivers": ["otlp"],
                        "processors": ["tail_sampling", "batch"],
                        "exporters": ["otlp_http"],
                    }
                },
            },
        }
        file = pathlib.Path(tmp) / "config.yaml"
        file.write_text(json.dumps(cfg))
        groups = (
            [("before", "after")] if args.uninterrupted else [("before",), ("after",)]
        )
        for phases in groups:
            proc = subprocess.Popen(
                [args.binary, "--config=" + str(file)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(80):
                    if proc.poll() is not None:
                        raise RuntimeError("collector exited")
                    try:
                        socket.create_connection(
                            ("127.0.0.1", port), timeout=0.1
                        ).close()
                        break
                    except OSError:
                        time.sleep(0.1)
                for phase in phases:
                    now = time.time_ns()
                    span = {
                        "traceId": "0123456789abcdef" * 2,
                        "spanId": ("01" if phase == "before" else "02") * 8,
                        "name": phase,
                        "startTimeUnixNano": str(now - 1000000),
                        "endTimeUnixNano": str(now),
                        "status": {
                            "code": 1 if args.late_error and phase == "before" else 2
                        },
                    }
                    if phase == "after":
                        span["parentSpanId"] = "01" * 8
                    body = json.dumps(
                        {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
                    ).encode()
                    with urllib.request.urlopen(
                        urllib.request.Request(
                            f"http://127.0.0.1:{port}/v1/traces",
                            body,
                            {"Content-Type": "application/json"},
                        ),
                        timeout=4,
                    ) as resp:
                        assert resp.status == 200
                    if phase == "before":
                        time.sleep(1)
                    else:
                        for _ in range(90):
                            if "after" in seen:
                                break
                            time.sleep(0.5)
                        assert "after" in seen, (
                            "control did not reach sink within decision window"
                        )
                print(phases, "before SIGTERM:", list(seen), flush=True)
            finally:
                proc.terminate()
                proc.wait(timeout=15)
            assert proc.returncode == 0
            print(phases, "after clean exit:", list(seen), flush=True)
        expected = (
            ["after"]
            if args.late_error and not args.uninterrupted
            else ["after", "before"]
        )
        assert sorted(seen) == expected, "unexpected delivery set or duplicate"
        sink.shutdown()


if __name__ == "__main__":
    main()
