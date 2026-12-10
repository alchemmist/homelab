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
from typing import cast, override

METRICS_PATH = "/metrics"
METRICS_OK = 200
WEBHOOK_NO_CONTENT = 204
CTL_TIMEOUT_SECONDS = 3
RECEIVE_TIMEOUT_SECONDS = 70
EVENT_POLL_SECONDS = 1
MONITOR_SHUTDOWN_SECONDS = 10
FAILED_STATE = "failed"


def free_port() -> int:
    """Pick one loopback port by binding and releasing an ephemeral socket."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return cast("int", sock.getsockname()[1])


def trial(root: Path) -> None:
    """Run the failed-user-unit -> webhook delivery chain end to end."""
    ident = secrets.token_hex(8)
    unit = f"private-api-notify-{ident}.service"
    events: queue.Queue[dict[str, object]] = queue.Queue()
    ctl = ["systemctl", "--user"]
    procs: list[sp.Popen[bytes]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        """Serve the trial unit state and collect the alert webhooks."""

        @override
        def log_message(self, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path != METRICS_PATH:
                self.send_error(404)
                return
            state = sp.check_output(
                [*ctl, "show", "--value", "-p", "ActiveState", unit],
                text=True,
                timeout=CTL_TIMEOUT_SECONDS,
            ).strip()
            body = f"socrat_private_api_trial_unit_failed {int(state == FAILED_STATE)}\n".encode()
            self.send_response(METRICS_OK)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path != "/" + ident:
                self.send_error(404)
                return
            payload = cast(
                "dict[str, object]",
                json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
            )
            events.put(payload)
            self.send_response(WEBHOOK_NO_CONTENT)
            self.end_headers()

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        web = server.server_port
        am = free_port()
        prom = free_port()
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

        def received(status: str) -> None:
            """Wait for the webhook receipt carrying the reviewed status."""
            end = time.monotonic() + RECEIVE_TIMEOUT_SECONDS
            while time.monotonic() < end:
                if any(p.poll() is not None for p in procs):
                    msg = "monitor exited"
                    raise RuntimeError(msg)
                try:
                    data = events.get(timeout=EVENT_POLL_SECONDS)
                except queue.Empty:
                    continue
                alerts = cast("list[dict[str, object]]", data["alerts"])
                if data["receiver"] == "local-proof" and any(
                    cast("str", alert["status"]) == status
                    and cast("dict[str, object]", alert["labels"]).get("trial_id") == ident
                    and cast("dict[str, object]", alert["labels"])["alertname"]
                    == "PrivateApiRestartRejectedTrial"
                    for alert in alerts
                ):
                    print(
                        f"local webhook received {status} for the unique failed-unit trial",
                        flush=True,
                    )
                    return
            raise TimeoutError(status)

        try:
            for monitor_list in [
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
                procs.extend(
                    sp.Popen(opts, stdout=sp.DEVNULL, stderr=sp.DEVNULL) for opts in monitor_list
                )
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
                ],
                check=False,
            )
            assert ret.returncode != 0
            received("firing")
            sp.run([*ctl, "reset-failed", unit], check=True)
            received("resolved")
        finally:
            for monitor in procs:
                monitor.terminate()
                monitor.wait(timeout=MONITOR_SHUTDOWN_SECONDS)
            if sp.run([*ctl, "is-failed", "--quiet", unit], check=False).returncode == 0:
                sp.run([*ctl, "reset-failed", unit], check=True)
            server.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        trial(Path(d))
