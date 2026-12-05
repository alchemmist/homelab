"""Anonymous fixed-path password route witness; never follow or print Location."""

import ipaddress
import json
import subprocess

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import CATALOG

HOST = "auth.socrat.alchemmist.xyz"
ROOT = "/change-password"
PATHS = (ROOT + "/", ROOT)
EXPECTED = {
    ROOT + "/": "https://" + HOST + ROOT,
    ROOT: "https://" + HOST + "/if/flow/default-authentication-flow/?next=%2Fchange-password",
}
MIN_LOOPBACK_PORT = 1024
MAX_LOOPBACK_PORT = 65535
EXPECTED_REPLICA_COUNT = 3
PROBE_TIMEOUT_SECONDS = 9


def sample(path: str, *, ip: str | None = None, local_port: int | None = None) -> str:
    """Probe one exact reviewed path over the reviewed transport; classify the witness."""
    if path not in EXPECTED or (ip is None) == (local_port is None):
        message = "invalid probe target"
        raise ValueError(message)
    if ip is not None:
        args = ["--proto", "=https", "--resolve", f"{HOST}:443:{ipaddress.IPv4Address(ip)}"]
        url = "https://" + HOST + path
    else:
        if type(local_port) is not int or not MIN_LOOPBACK_PORT <= local_port <= MAX_LOOPBACK_PORT:
            message = "invalid loopback port"
            raise ValueError(message)
        args = ["--proto", "=http", "--header", "Host: " + HOST]
        url = f"http://127.0.0.1:{local_port}" + path
    try:
        r = command(
            [
                "curl",
                "--disable",
                "--noproxy",
                "*",
                "--silent",
                "--max-time",
                "7",
                "--max-filesize",
                "8192",
                "--output",
                "/dev/null",
                "--write-out",
                "%{response_code}\\n%header{location}",
                *args,
                url,
            ],
            allowed=range(-128, 256),
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "client-failed"
    if r.returncode:
        return "transfer-unverified"
    status, sep, location = r.stdout.partition("\n")
    if not sep or "\n" in location or "\r" in location:
        return "unexpected-response"
    if status == "302" and location == EXPECTED[path]:
        return "matched"
    if status == "502":
        return "http-502"
    return "unexpected-response"


def _replica_ips(sites: object) -> dict[str, str] | None:
    """Return the three distinct reviewed public addresses or None for any invalid entry."""
    if not isinstance(sites, dict) or set(sites) != {"home", "nl", "moscow"}:
        return None
    ips: dict[str, str] = {}
    for site, data in sites.items():
        if not isinstance(data, dict) or not isinstance(data.get("publicIP"), str):
            return None
        ips[str(site)] = str(ipaddress.IPv4Address(data["publicIP"]))
    if len(set(ips.values())) != EXPECTED_REPLICA_COUNT:
        return None
    return ips


def main() -> int:
    """Witness every replica's anonymous password redirect once; exit 1 on any deviation."""
    ips: dict[str, str] | None
    try:
        sites = yaml.safe_load(CATALOG.read_text())["replicas"]
        ips = _replica_ips(sites)
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        ips = None
    if ips is None:
        print(json.dumps({"error": "invalid-entrance-inventory"}))
        return 1
    results = {s: {path: sample(path, ip=ip) for path in PATHS} for s, ip in ips.items()}
    print(json.dumps(results, sort_keys=True))
    return int(any(v != "matched" for row in results.values() for v in row.values()))


if __name__ == "__main__":
    raise SystemExit(main())
