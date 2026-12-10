"""Bounded Home rehearsal: failed user unit -> Prometheus -> Alertmanager -> private webhook."""

import http.server
import json
import queue
import secrets
import socket
import subprocess as sp
import tempfile
import threading
import time
from pathlib import Path


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def trial(root):
    ident = secrets.token_hex(8)
    unit = f"private-api-notify-{ident}.service"
    events = queue.Queue()
    ctl = ["systemctl", "--user"]
    procs = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            state = sp.check_output(
                ctl + ["show", "--value", "-p", "ActiveState", unit],
                text=True,
                timeout=3,
            ).strip()
            body = f"socrat_private_api_trial_unit_failed {int(state == 'failed')}\n".encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != "/" + ident:
                self.send_error(404)
                return
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            events.put(payload)
            self.send_response(204)
            self.end_headers()

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        web = server.server_port
        am = port()
        prom = port()
        (root / "am.yml").write_text(f"""route:
  receiver: local-proof
  group_wait: 0s
  group_interval: 1s
  repeat_interval: 1h
receivers:
- name: local-proof
  webhook_configs:
  - url: http://127.0.0.1:{web}/{ident}
    send_resolved: true
""")
        (root / "prom.yml").write_text(f"""global:
  scrape_interval: 1s
  evaluation_interval: 1s
rule_files: [{root}/rules.yml]
alerting:
  alertmanagers:
  - static_configs:
    - targets: ['127.0.0.1:{am}']
scrape_configs:
- job_name: private-api-trial
  static_configs:
  - targets: ['127.0.0.1:{web}']
""")
        (root / "rules.yml").write_text(f"""groups:
- name: private-api-trial
  rules:
  - alert: PrivateApiRestartRejectedTrial
    expr: socrat_private_api_trial_unit_failed == 1
    labels: {{trial_id: '{ident}', region: home}}
""")

        def received(status):
            end = time.monotonic() + 70
            while time.monotonic() < end:
                if any(p.poll() is not None for p in procs):
                    raise RuntimeError("monitor exited")
                try:
                    data = events.get(timeout=1)
                except queue.Empty:
                    continue
                if data["receiver"] == "local-proof" and any(
                    a["status"] == status
                    and a["labels"].get("trial_id") == ident
                    and a["labels"]["alertname"] == "PrivateApiRestartRejectedTrial"
                    for a in data["alerts"]
                ):
                    print(
                        f"local webhook received {status} for the unique failed-unit trial",
                        flush=True,
                    )
                    return
            raise TimeoutError(status)

        try:
            for opts in [
                [
                    "prometheus-alertmanager",
                    "--config.file=" + str(root / "am.yml"),
                    "--storage.path=" + str(root / "am"),
                    "--cluster.listen-address=",
                    f"--web.listen-address=127.0.0.1:{am}",
                ],
                [
                    "prometheus",
                    "--config.file=" + str(root / "prom.yml"),
                    "--storage.tsdb.path=" + str(root / "prom"),
                    f"--web.listen-address=127.0.0.1:{prom}",
                ],
            ]:
                procs.append(sp.Popen(opts, stdout=sp.DEVNULL, stderr=sp.DEVNULL))
            ret = sp.run(
                [
                    "systemd-run",
                    "--user",
                    "--wait",
                    "--quiet",
                    "--unit",
                    unit,
                    "-p",
                    "ExecStartPre=/usr/bin/false",
                    "/usr/bin/true",
                ]
            )
            assert ret.returncode != 0
            received("firing")
            sp.run(ctl + ["reset-failed", unit], check=True)
            received("resolved")
        finally:
            for p in procs:
                p.terminate()
                p.wait(timeout=10)
            if sp.run(ctl + ["is-failed", "--quiet", unit]).returncode == 0:
                sp.run(ctl + ["reset-failed", unit], check=True)
            server.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        trial(Path(d))
