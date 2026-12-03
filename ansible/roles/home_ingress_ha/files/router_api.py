"""Fetch and reconcile port-forwarding rules on the home router API."""

from __future__ import annotations

import argparse
import html
import ipaddress
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    type Forward = dict[str, str]
    type Forwards = list[dict[str, str]]
    type Request = Callable[[str, Mapping[str, str] | None], str]

FIELDS = ("ip", "local_port", "protocol", "remote_ip", "external_port", "wan", "status", "comment")
FORWARD_TABLE_FIELDS = 9
READBACK_ATTEMPTS = 5
READBACK_SETTLE_SECONDS = 1
# The router UI stores "any remote client" as the IPv4 wildcard address, the
# only address this reconciler accepts in the remote_ip column.
WILDCARD_REMOTE_IP = str(ipaddress.IPv4Address(0))
# The router obfuscates credentials by indexing the page alphabet from the first
# printable ASCII character, the space that follows every ASCII control code.
PRINTABLE_ASCII_OFFSET = ord(" ")


def parse_forwards(page: str) -> Forwards:
    """Read the forwarding table out of one router UI page, selector included."""
    rows: Forwards = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.DOTALL | re.IGNORECASE):
        selected = re.search(r'name="(select\d+)"', row)
        if not selected:
            continue
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.DOTALL | re.IGNORECASE)
        values = [html.unescape(re.sub(r"<[^>]*>", "", cell)).strip() for cell in cells]
        if len(values) != FORWARD_TABLE_FIELDS:
            msg = "Unexpected router forwarding table format"
            raise ValueError(msg)
        entry = dict(zip(FIELDS, values[:8], strict=True))
        entry["selector"] = selected.group(1)
        rows.append(entry)
    if not rows:
        msg = "Missing router forwarding table"
        raise ValueError(msg)
    return rows


def canonical(rows: Sequence[Mapping[str, str]]) -> list[tuple[str, ...]]:
    """Reduce rows to comparable tuples so row order cannot matter."""
    return sorted(tuple(row[field] for field in FIELDS) for row in rows)


def forward_matches(rows: Sequence[Mapping[str, str]], expected: Mapping[str, str]) -> bool:
    """Report whether rows are exactly one expected forward, ignoring row order."""
    return canonical(rows) == canonical([expected])


class Router:
    """Router HTTP API client using authenticated requests."""

    def __init__(self, credentials: Mapping[str, str], address: str) -> None:
        """Log in through the router web UI and keep the session cookie for later calls."""
        self.base = "http://" + str(ipaddress.IPv4Address(address))
        self.cookie: str | None = None
        page = self.request("/login.htm")
        match = re.search(r"var map2 = '(.*?)';", page)
        if not match:
            msg = "Unsupported router authentication page"
            raise ValueError(msg)
        alphabet = match.group(1).replace("\\\\", "\\").replace("\\'", "'")
        plain = credentials["username"] + credentials["password"]
        if any(
            ord(char) < PRINTABLE_ASCII_OFFSET
            or ord(char) - PRINTABLE_ASCII_OFFSET >= len(alphabet)
            for char in plain
        ):
            msg = "Unsupported credential character"
            raise ValueError(msg)
        credit = "".join(alphabet[ord(char) - PRINTABLE_ASCII_OFFSET] for char in plain)
        page = self.request(
            "/boafrm/formLoginCookie",
            {
                "credit": credit,
                "login": "",
                "pass": "",
                "next_link": "/",
                "continue": "Войти",
            },
        )
        match = re.search(r'document.cookie = "(cookie_auth=[^;"\r\n]+)', page)
        if not match:
            msg = "Router authentication failed"
            raise ValueError(msg)
        self.cookie = match.group(1)

    def request(self, path: str, data: Mapping[str, str] | None = None) -> str:
        """GET/POST the router web UI, reusing the session cookie when present."""
        encoded = None if data is None else urllib.parse.urlencode(data).encode()
        headers: dict[str, str] = {} if self.cookie is None else {"Cookie": self.cookie}
        request = urllib.request.Request(self.base + path, data=encoded, headers=headers)
        with urllib.request.urlopen(request, timeout=15) as response:
            body: bytes = response.read()
        return body.decode("utf-8")

    def forwards(self) -> Forwards:
        """Return the parsed port-forwarding table from the router UI."""
        return parse_forwards(self.request("/portfw.htm"))

    def verify(self, expected: Sequence[Mapping[str, str]]) -> Forwards:
        """Poll forwards until they match the expected state, then return them."""
        for attempt in range(READBACK_ATTEMPTS):
            rows = self.forwards()
            if canonical(rows) == canonical(expected):
                return rows
            if attempt < READBACK_ATTEMPTS - 1:
                time.sleep(READBACK_SETTLE_SECONDS)
        msg = "Router forwarding readback does not match expected state"
        raise RuntimeError(msg)

    def replace(
        self,
        expected_rows: Sequence[Mapping[str, str]],
        old: Mapping[str, str],
        new: Mapping[str, str],
    ) -> Forwards:
        """Replace exactly one existing forward with a new entry after verification."""
        rows = self.verify(expected_rows)
        matching = [row for row in rows if canonical([row]) == canonical([old])]
        if len(matching) != 1:
            msg = "Expected old forward is not unique"
            raise RuntimeError(msg)
        remaining = [row for row in rows if row is not matching[0]]
        try:
            self.request(
                "/boafrm/formPortFw",
                {
                    matching[0]["selector"]: "ON",
                    "deleteSelPortFw": "Удалить выбранное",
                    "submit-url": "/portfw.htm",
                },
            )
            self.verify(remaining)
            self.add(new)
            return self.verify([*remaining, new])
        except Exception:
            current = self.forwards()
            if canonical(current) == canonical([*remaining, new]):
                return current
            if canonical(current) == canonical(remaining):
                self.add(old)
                self.verify([*remaining, old])
            raise

    def add(self, row: Mapping[str, str]) -> None:
        """Add one enabled WAN2 TCP forward through the router form endpoint."""
        if row["protocol"] != "TCP" or row["wan"] != "Wan2" or row["status"] != "Enabled":
            msg = "Only enabled WAN2 TCP forwarding is supported"
            raise ValueError(msg)
        self.request(
            "/boafrm/formPortFw",
            {
                "enabled": "ON",
                "WAN2": "ON",
                "ip": row["ip"],
                "protocol": "1",
                "fromPort": row["local_port"],
                "toPort": row["local_port"],
                "externalFromPort": row["external_port"],
                "externalToPort": row["external_port"],
                "rmtip": row["remote_ip"],
                "comment": row["comment"],
                "save_apply": "Применить",
                "addPortFwFlag": "1",
                "submit-url": "/portfw.htm",
            },
        )


def main() -> None:
    """Read the table, or move the reviewed web forwards when apply is requested."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--router", default="192.168.0.1")
    parser.add_argument("--expected-old")
    parser.add_argument("--destination")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    router = Router(json.load(sys.stdin), args.router)
    rows = router.forwards()
    if not args.apply:
        print(json.dumps({"forwards": rows}, indent=2))
        return
    if not args.expected_old or not args.destination:
        parser.error("--apply requires --expected-old and --destination")
    old_ip = str(ipaddress.IPv4Address(args.expected_old))
    destination = str(ipaddress.IPv4Address(args.destination))
    if old_ip == destination:
        msg = "Old and destination addresses must differ"
        raise ValueError(msg)
    targets: list[dict[str, str]] = []
    for port, comment in [("80", "socrat-http"), ("443", "socrat-https")]:
        matches = [row for row in rows if row["external_port"] == port]
        expected = dict(
            zip(
                FIELDS,
                [old_ip, port, "TCP", WILDCARD_REMOTE_IP, port, "Wan2", "Enabled", comment],
                strict=True,
            )
        )
        if len(matches) != 1 or not forward_matches(matches, expected):
            msg = "Forward does not match explicit expected old state: " + port
            raise RuntimeError(msg)
        targets.append(matches[0])
    completed: list[tuple[dict[str, str], dict[str, str]]] = []
    try:
        for old in targets:
            new = dict(old, ip=destination)
            rows = router.replace(rows, old, new)
            completed.append((old, new))
    except Exception:
        for old, new in reversed(completed):
            rows = router.replace(rows, new, old)
        raise
    print(json.dumps({"changed": True, "forwards": rows}, indent=2))


if __name__ == "__main__":
    main()
