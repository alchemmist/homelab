"""Bounded Home textfile freshness rehearsal; no production targets or notification routes."""

import argparse
import json
import secrets
import socket
import subprocess as sp
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from tools.private_api_dns.unit_metrics import collect

LEAF_WARNING_WINDOW_SECONDS = 20
LEAF_CRITICAL_WINDOW_SECONDS = 40
LEAF_REPLACEMENT_VALIDITY_SECONDS = 600
LEAF_RECOVERY_WINDOW_SECONDS = 15
LEAF_REPLACEMENT_FLOOR_SECONDS = 300
UNIT_OBSERVATION_WINDOW_SECONDS = 190
UNIT_RUNTIME_MAX_SECONDS = 250
UNIT_SLEEP_SECONDS = 245
UNIT_LIFETIME_SECONDS = 205
FRESH_RECOVERY_WINDOW_SECONDS = 10


def port() -> int:
    """Pick one free local port ahead of the child launches."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return cast("int", s.getsockname()[1])


def trial(root: Path, rules: Path, *, leaf: bool = False) -> None:
    """Run one textfile observation trial, isolated from production targets."""
    unit = f"private-api-textfile-{secrets.token_hex(8)}.service"
    exp = port()
    prom = port()
    files = root / "textfiles"
    files.mkdir()
    procs: list[sp.Popen[bytes]] = []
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

    def query(q: str) -> list[dict[str, object]]:
        """Run one isolated Prometheus instant query."""
        with http.open(
            f"http://127.0.0.1:{prom}/api/v1/query?" + urlencode({"query": q}),
            timeout=2,
        ) as r:
            return cast("list[dict[str, object]]", json.load(r)["data"]["result"])

    def wait(fn: Callable[[], object], seconds: float) -> None:
        """Poll the expectation, failing closed if any child exits early."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if any(p.poll() is not None for p in procs):
                msg = "trial child exited"
                raise RuntimeError(msg)
            try:
                if fn():
                    return
            except URLError:
                pass
            time.sleep(1)
        msg = "expectation not reached"
        raise TimeoutError(msg)

    def sample() -> None:
        """Write one fresh textfile sample for the running unit."""
        collect(files, "home", systemctl=("systemctl", "--user"), unit=unit)

    def firing() -> set[object]:
        """Return the set of currently firing alert names."""
        return {
            cast("dict[str, object]", s["metric"])["alertname"]
            for s in query('ALERTS{alertstate="firing"}')
        }

    try:
        if not leaf:
            sp.run(
                [
                    "systemd-run",
                    "--user",
                    "--quiet",
                    "--collect",
                    "--unit",
                    unit,
                    "-p",
                    f"RuntimeMaxSec={UNIT_RUNTIME_MAX_SECONDS}",
                    "/usr/bin/sleep",
                    str(UNIT_SLEEP_SECONDS),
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
            procs.extend([sp.Popen(args, stdout=sp.DEVNULL, stderr=sp.DEVNULL)])
        if leaf:
            from datetime import UTC, datetime, timedelta

            from tools.private_api_dns.leaf_metrics import collect as leaf_collect

            def issue(seconds: float) -> None:
                """Issue one leaf bundle expiring after the given seconds."""
                end = (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y%m%d%H%M%SZ")
                key = root / "key"
                crt = root / "crt"
                bundle = root / "bundle"
                sp.run(
                    [
                        "openssl",
                        "req",
                        "-new",
                        "-x509",
                        "-newkey",
                        "ec",
                        "-pkeyopt",
                        "ec_paramgen_curve:prime256v1",
                        "-nodes",
                        "-subj",
                        "/CN=socrat-api-readyz-home",
                        "-not_after",
                        end,
                        "-keyout",
                        key,
                        "-out",
                        crt,
                    ],
                    capture_output=True,
                    check=True,
                )
                bundle.write_bytes(crt.read_bytes() + key.read_bytes())
                leaf_collect(files, "home", bundle)

            issue(UNIT_LIFETIME_SECONDS)
            wait(
                lambda: firing() == {"SocratPrivateApiHomeProbeExpiryWarning"},
                LEAF_WARNING_WINDOW_SECONDS,
            )
            wait(
                lambda: firing() == {"SocratPrivateApiHomeProbeExpiryCritical"},
                LEAF_CRITICAL_WINDOW_SECONDS,
            )
            issue(LEAF_REPLACEMENT_VALIDITY_SECONDS)
            wait(
                lambda: (
                    query(
                        "socrat_private_api_probe_file:remaining_seconds "
                        f"> {LEAF_REPLACEMENT_FLOOR_SECONDS}"
                    )
                    and not firing()
                ),
                LEAF_RECOVERY_WINDOW_SECONDS,
            )
            print("Observed warning, clock-driven critical, then recovery after replacement")
            return
        wait(
            lambda: (
                query('socrat_private_api_unit:fresh{region="home",job="private-api-isolated"}')
                and not firing()
            ),
            20,
        )
        wait(
            lambda: firing() == {"SocratPrivateApiHomeUnitObservationMissing"},
            UNIT_OBSERVATION_WINDOW_SECONDS,
        )
        assert bool(query('up{job="private-api-isolated"} == 1'))
        assert bool(query('socrat_private_api_unit_active{region="home"} == 1'))
        assert bool(query("node_textfile_scrape_error == 0"))
        print(
            "exporter still up and exporting active=1; only missing-observation alert firing",
            flush=True,
        )
        sample()
        wait(
            lambda: query('socrat_private_api_unit:fresh{region="home"}') and not firing(),
            FRESH_RECOVERY_WINDOW_SECONDS,
        )
        print("fresh collection cleared the alert", flush=True)
    finally:
        for p in procs:
            p.terminate()
            p.wait(timeout=10)
        if not leaf:
            sp.run(["systemctl", "--user", "stop", unit], check=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("rules", type=Path)
    p.add_argument("--leaf", action="store_true")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as d:
        trial(Path(d), args.rules.resolve(strict=True), leaf=args.leaf)
