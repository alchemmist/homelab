"""Exercise the installed Alertmanager sender against a local, synthetic webhook only."""

import datetime
import http.server
import json
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request


def main():
    # Refuse to run on the host network, even if invoked by mistake.
    if set(pathlib.Path("/sys/class/net").iterdir()) != {
        pathlib.Path("/sys/class/net/lo")
    }:
        raise RuntimeError("private loopback-only network required")
    codes = []
    group_keys = []

    class Sink(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert data["receiver"] == "fixture" and all(
                a["labels"]["alertname"] == "SyntheticOnly" for a in data["alerts"]
            )
            code = 503 if not codes else 200
            group_keys.append(data["groupKey"])
            self.send_response(code)
            self.end_headers()
            codes.append(code)

    with (
        http.server.HTTPServer(("127.0.0.1", 0), Sink) as sink,
        tempfile.TemporaryDirectory() as tmp,
    ):
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cfg = pathlib.Path(tmp) / "config.json"
        cfg.write_text(
            json.dumps(
                {
                    "route": {
                        "receiver": "fixture",
                        "group_wait": "1s",
                        "group_interval": "30s",
                        "repeat_interval": "1h",
                    },
                    "receivers": [
                        {
                            "name": "fixture",
                            "webhook_configs": [
                                {
                                    "url": f"http://127.0.0.1:{sink.server_port}/synthetic",
                                    "send_resolved": False,
                                }
                            ],
                        }
                    ],
                }
            )
        )
        proc = subprocess.Popen(
            [
                sys.argv[1],
                "--config.file=" + str(cfg),
                "--storage.path=" + tmp,
                "--web.listen-address=127.0.0.1:" + str(port),
                "--cluster.listen-address=",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{port}"
        try:
            for _ in range(80):
                if proc.poll() is not None:
                    raise RuntimeError("fixture Alertmanager exited")
                try:
                    with client.open(base + "/-/ready", timeout=1) as r:
                        assert r.status == 200
                    break
                except OSError:
                    time.sleep(0.1)
            end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
                minutes=5
            )
            body = json.dumps(
                [{"labels": {"alertname": "SyntheticOnly"}, "endsAt": end.isoformat()}]
            ).encode()
            req = urllib.request.Request(
                base + "/api/v2/alerts", body, {"Content-Type": "application/json"}
            )
            with client.open(req, timeout=3) as r:
                assert r.status == 200
            for _ in range(100):
                if len(codes) >= 2:
                    break
                time.sleep(0.25)
            assert codes == [503, 200] and group_keys[0] == group_keys[1]
            print("synthetic webhook: 503 then 200, same group; no external route")
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            sink.shutdown()


if __name__ == "__main__":
    main()
