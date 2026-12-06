"""Check two fixed, stateless formatter results at a catalogued public entrance."""

import ipaddress
import json
import subprocess

import yaml

from ci.quality.closed_formatter_action import HOST, LIMIT, PATH, _unique
from ci.quality.common import raw_command_input
from ci.quality.public_web import CATALOG

CASES = (("int   value=1;", "int value = 1;"), ("int   other=2;", "int other = 2;"))
CURL = "/usr/bin/curl"
EXPECTED_REPLICAS = {"home", "nl", "moscow"}


def _response_verdict(sep: bytes, body: bytes, meta: bytes, expected: str) -> str | None:
    """Judge one raw public response against the pinned formatter result."""
    if (
        not sep
        or len(body) > LIMIT
        or meta.partition(b";")[0].strip().lower() != b"200 application/json"
    ):
        return "unexpected-response"
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return "unexpected-response"
    try:
        data = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return "unexpected-result"
    if data == {"formatted": expected + "\n"}:
        return None
    return "unexpected-result"


def _probe_once(peer: str, code: str, expected: str) -> str | None:
    """Probe the entrance with one formatter request and report any refusal."""
    request = {
        "formatter": "clang-format",
        "config": "BasedOnStyle: LLVM\n",
        "code": code + "\n",
    }
    try:
        r = raw_command_input(
            [
                CURL,
                "--disable",
                "--noproxy",
                "*",
                "--proto",
                "=https",
                "--silent",
                "--max-time",
                "7",
                "--max-filesize",
                str(LIMIT),
                "--resolve",
                f"{HOST}:443:{peer}",
                "--header",
                "Content-Type: application/json",
                "--header",
                "Accept-Encoding: identity",
                "--data-binary",
                "@-",
                "--write-out",
                "\\n%{response_code} %{content_type}",
                f"https://{HOST}{PATH}",
            ],
            stdin_bytes=json.dumps(request).encode("ascii"),
            timeout=9,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "transfer-unverified"
    if r.returncode:
        return "transfer-unverified"
    body, sep, meta = r.stdout.rpartition(b"\n")
    return _response_verdict(sep, body, meta, expected)


def sample(ip: str) -> str:
    """Sample both fixed formatter results at the catalogued public entrance."""
    peer = str(ipaddress.IPv4Address(ip))
    for code, expected in CASES:
        outcome = _probe_once(peer, code, expected)
        if outcome is not None:
            return outcome
    return "matched"


def main() -> int:
    """Check both fixed formatter results on every catalogued replica."""
    sites = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))["replicas"]
    ips = {s: str(ipaddress.IPv4Address(d["publicIP"])) for s, d in sites.items()}
    if set(ips) != EXPECTED_REPLICAS or len(set(ips.values())) != len(EXPECTED_REPLICAS):
        failure = "unexpected entrance inventory"
        raise ValueError(failure)
    results = {s: sample(ip) for s, ip in ips.items()}
    print(json.dumps(results, sort_keys=True))
    return int(any(v != "matched" for v in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
