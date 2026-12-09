"""Bounded Home textfile freshness rehearsal; no production targets or notification routes."""

import argparse
import json
from pathlib import Path
import secrets
import socket
import subprocess as sp
import tempfile
import time
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler
from urllib.error import URLError

from unit_metrics import collect


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def trial(root, rules):
    unit = f"private-api-textfile-{secrets.token_hex(8)}.service"
    exp = port()
    prom = port()
    files = root / "textfiles"
    files.mkdir()
    procs = []
    http = build_opener(ProxyHandler({}))
    (root / "prom.yml").write_text(f"""global:
  scrape_interval: 1s
  evaluation_interval: 1s
rule_files: [{rules}]
scrape_configs:
- job_name: private-api-isolated
  static_configs:
  - targets: ['127.0.0.1:{exp}']
""")

    def query(q):
        with http.open(
            f"http://127.0.0.1:{prom}/api/v1/query?" + urlencode({"query": q}),
            timeout=2,
        ) as r:
            return json.load(r)["data"]["result"]

    def wait(fn, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if any(p.poll() is not None for p in procs):
                raise RuntimeError("trial child exited")
            try:
                if fn():
                    return
            except URLError:
                pass
            time.sleep(1)
        raise TimeoutError("expectation not reached")

    def sample():
        collect(files, "home", systemctl=("systemctl", "--user"), unit=unit)

    def firing():
        return {s["metric"]["alertname"] for s in query('ALERTS{alertstate="firing"}')}

    try:
        sp.run(
            [
                "systemd-run",
                "--user",
                "--quiet",
                "--collect",
                "--unit",
                unit,
                "-p",
                "RuntimeMaxSec=250",
                "/usr/bin/sleep",
                "245",
            ],
            check=True,
        )
        sample()
        for args in [
            [
                "prometheus-node-exporter",
                "--collector.disable-defaults",
                "--collector.textfile",
                f"--collector.textfile.directory={files}",
                f"--web.listen-address=127.0.0.1:{exp}",
            ],
            [
                "prometheus",
                f"--config.file={root}/prom.yml",
                f"--storage.tsdb.path={root}/tsdb",
                f"--web.listen-address=127.0.0.1:{prom}",
            ],
        ]:
            procs.append(sp.Popen(args, stdout=sp.DEVNULL, stderr=sp.DEVNULL))
        wait(
            lambda: (
                query(
                    'socrat_private_api_unit:fresh{region="home",job="private-api-isolated"}'
                )
                and not firing()
            ),
            20,
        )
        wait(lambda: firing() == {"SocratPrivateApiHomeUnitObservationMissing"}, 190)
        assert (
            query('up{job="private-api-isolated"} == 1')
            and query('socrat_private_api_unit_active{region="home"} == 1')
            and query("node_textfile_scrape_error == 0")
        )
        print(
            "exporter still up and exporting active=1; only missing-observation alert firing",
            flush=True,
        )
        sample()
        wait(
            lambda: (
                query('socrat_private_api_unit:fresh{region="home"}') and not firing()
            ),
            10,
        )
        print("fresh collection cleared the alert", flush=True)
    finally:
        for p in procs:
            p.terminate()
            p.wait(timeout=10)
        sp.run(["systemctl", "--user", "stop", unit], check=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("rules", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as d:
        trial(Path(d), args.rules.resolve(strict=True))
