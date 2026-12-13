"""Loopback SIGTERM and SIGHUP trials; never uses a production queue, receiver or exporter."""

import argparse
import http.server
import json
import pathlib
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from typing import cast, override

import yaml


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("template", type=pathlib.Path)
    scenario = parser.add_mutually_exclusive_group()
    scenario.add_argument(
        "--after-decision",
        action="store_true",
        help="Wait for an ERROR parent at the sink before submitting a late OK child",
    )
    scenario.add_argument(
        "--late-error",
        action="store_true",
        help="Only the post-restart child has ERROR status",
    )
    transition = parser.add_mutually_exclusive_group()
    transition.add_argument(
        "--reload",
        action="store_true",
        help="Change the exporter destination and signal only the fixture child",
    )
    transition.add_argument(
        "--uninterrupted",
        action="store_true",
        help="Control: send both spans to one sampler process",
    )
    args = parser.parse_args()
    template = yaml.safe_load(args.template.read_text())
    seen: list[str] = []
    destinations: list[int] = []
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    class Sink(http.server.BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            destinations.append(cast("http.server.HTTPServer", self.server).server_port)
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
        http.server.HTTPServer(("127.0.0.1", 0), Sink) as alternate,
        tempfile.TemporaryDirectory() as tmp,
    ):
        for server in (sink, alternate):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cfg = {
            "extensions": {"file_storage": {"directory": tmp, "fsync": True}},
            "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"127.0.0.1:{port}"}}}},
            "processors": {k: template["processors"][k] for k in ("tail_sampling", "batch")},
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
            [("before", "after")]
            if args.uninterrupted or args.reload
            else [("before",), ("after",)]
        )
        for phases in groups:
            log = pathlib.Path(tmp) / "fixture.log"
            with log.open("wb") as stderr:
                proc = subprocess.Popen(
                    [args.binary, "--config=" + str(file)],
                    stdout=subprocess.DEVNULL,
                    stderr=stderr,
                )
            try:
                for _ in range(80):
                    if proc.poll() is not None:
                        raise RuntimeError("collector exited")
                    try:
                        socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                        break
                    except OSError:
                        time.sleep(0.1)
                for phase in phases:
                    if args.reload and phase == "after":
                        # Wait for the new pipeline, not just a still-open receiver socket.
                        cast("dict[str, dict[str, object]]", cfg["exporters"])["otlp_http"][
                            "endpoint"
                        ] = f"http://127.0.0.1:{alternate.server_port}"
                        file.write_text(json.dumps(cfg))
                        proc.send_signal(signal.SIGHUP)
                        for _ in range(100):
                            if proc.poll() is not None:
                                raise RuntimeError("collector exited during reload")
                            if log.read_bytes().count(b"Everything is ready") >= 2:
                                break
                            time.sleep(0.1)
                        else:
                            raise RuntimeError("second collector startup not observed")
                    now = time.time_ns()
                    ok = (args.late_error and phase == "before") or (
                        args.after_decision and phase == "after"
                    )
                    span = {
                        "traceId": "0123456789abcdef" * 2,
                        "spanId": ("01" if phase == "before" else "02") * 8,
                        "name": phase,
                        "startTimeUnixNano": str(now - 1000000),
                        "endTimeUnixNano": str(now),
                        "status": {"code": 1 if ok else 2},
                    }
                    if phase == "after":
                        span["parentSpanId"] = "01" * 8
                    body = json.dumps(
                        {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
                    ).encode()
                    with opener.open(
                        urllib.request.Request(
                            f"http://127.0.0.1:{port}/v1/traces",
                            body,
                            {"Content-Type": "application/json"},
                        ),
                        timeout=4,
                    ) as resp:
                        assert resp.status == 200
                    if phase == "before" and not args.after_decision:
                        time.sleep(1)
                        continue
                    for _ in range(90):
                        if phase in seen:
                            break
                        time.sleep(0.5)
                    if not (args.after_decision and phase == "after" and not args.uninterrupted):
                        assert phase in seen, (
                            "expected span did not reach sink within decision window"
                        )
                    if args.after_decision and phase == "before":
                        print("parent delivered before child submission", flush=True)
                print(phases, "before SIGTERM:", list(seen), flush=True)
            finally:
                proc.terminate()
                proc.wait(timeout=15)
            assert proc.returncode == 0
            print(phases, "after clean exit:", list(seen), flush=True)
        expected = ["after", "before"]
        if not args.uninterrupted:
            if args.late_error:
                expected = ["after"]
            elif args.after_decision:
                expected = ["before"]
        assert sorted(seen) == expected, "unexpected delivery set or duplicate"
        if args.reload:
            print(
                "delivery ports (old/new):",
                destinations.count(sink.server_port),
                destinations.count(alternate.server_port),
            )
            if args.late_error:
                assert destinations == [alternate.server_port]
        for server in (sink, alternate):
            server.shutdown()


if __name__ == "__main__":
    main()
