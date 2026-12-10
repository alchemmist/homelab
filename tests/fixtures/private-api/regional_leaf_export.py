"""Read a disposable regional combined PEM via an isolated native node exporter."""

import argparse
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from tools.private_api_dns.leaf_metrics import collect
from tools.private_api_dns.unit_metrics import REGIONS


def trial(root, region):
    out = root / "metrics"
    out.mkdir()
    key = root / "key"
    crt = root / "crt"
    pem = root / "bundle"
    subprocess.run(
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
            f"/CN=socrat-api-readyz-{region}",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            crt,
        ],
        capture_output=True,
        check=True,
    )
    pem.write_bytes(crt.read_bytes() + key.read_bytes())
    collect(out, region, pem)
    f = out / "private-api-probe-expiry.prom"
    before = f.read_bytes()
    mtime = f.stat().st_mtime_ns
    try:
        collect(out, next(r for r in REGIONS if r != region), pem)
    except ValueError as exc:
        if str(exc) != "UNEXPECTED_LEAF_SUBJECT":
            raise
    else:
        raise RuntimeError("FOREIGN_REGION_ACCEPTED")
    if f.read_bytes() != before or f.stat().st_mtime_ns != mtime:
        raise RuntimeError("FAILED_SAMPLE_REFRESHED")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen(
        [
            "/usr/local/lib/homelab-otel/node_exporter",
            "--collector.disable-defaults",
            "--collector.textfile",
            f"--collector.textfile.directory={out}",
            f"--web.listen-address=127.0.0.1:{port}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        http = build_opener(ProxyHandler({}))
        end = time.monotonic() + 6
        while time.monotonic() < end:
            if proc.poll() is not None:
                raise RuntimeError("EXPORTER_EXITED")
            try:
                with http.open(f"http://127.0.0.1:{port}/metrics", timeout=2) as r:
                    lines = r.read().decode().splitlines()
                    break
            except URLError:
                time.sleep(0.1)
        else:
            raise TimeoutError("EXPORTER_UNAVAILABLE")
        samples = [s.split() for s in lines if s.startswith("socrat_private_api_")]
        expected = dict(s.split() for s in before.decode().splitlines())
        assert len(samples) == len(expected) == 2
        for label, value in samples:
            assert float(value) == float(expected.pop(label))
        assert not expected and "node_textfile_scrape_error 0" in lines
        assert all(word not in before for word in (b"CERTIFICATE", b"PRIVATE KEY"))
        print(
            f"{region}: both public expiry samples matched; foreign-region collection refused without refreshing the file"
        )
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("region", choices=REGIONS)
    a = p.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as d:
        trial(Path(d), a.region)
