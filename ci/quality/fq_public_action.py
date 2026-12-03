"""Check two fixed, stateless formatter results at a catalogued public entrance."""

import ipaddress
import json
import subprocess

import yaml

from ci.quality.closed_formatter_action import HOST, LIMIT, PATH, _unique
from ci.quality.public_web import CATALOG

CASES = (("int   value=1;", "int value = 1;"), ("int   other=2;", "int other = 2;"))


def sample(ip):
    peer = str(ipaddress.IPv4Address(ip))
    for code, expected in CASES:
        request = {
            "formatter": "clang-format",
            "config": "BasedOnStyle: LLVM\n",
            "code": code + "\n",
        }
        try:
            r = subprocess.run(
                [
                    "curl",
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
                input=json.dumps(request).encode("ascii"),
                capture_output=True,
                timeout=9,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "transfer-unverified"
        if r.returncode:
            return "transfer-unverified"
        body, sep, meta = r.stdout.rpartition(b"\n")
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
        if data != {"formatted": expected + "\n"}:
            return "unexpected-result"
    return "matched"


def main():
    sites = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))["replicas"]
    ips = {s: str(ipaddress.IPv4Address(d["publicIP"])) for s, d in sites.items()}
    if set(ips) != {"home", "nl", "moscow"} or len(set(ips.values())) != 3:
        raise ValueError("unexpected entrance inventory")
    results = {s: sample(ip) for s, ip in ips.items()}
    print(json.dumps(results, sort_keys=True))
    return int(any(v != "matched" for v in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
