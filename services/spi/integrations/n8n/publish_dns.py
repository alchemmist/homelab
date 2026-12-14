"""Publish the Git-derived SPI URL migration using an operator's fresh native OIDC login."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from dns_save_request import forward
from plan_service_dns import WORKFLOW_ID
from verify_service_dns import verify

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import APIRequest, APIRequestResponse

ORIGIN = "https://n8n.socrat.alchemmist.xyz"
URL = f"{ORIGIN}/rest/workflows/{WORKFLOW_ID}"
FIELDS = (
    "id",
    "name",
    "active",
    "versionId",
    "activeVersionId",
    "nodes",
    "connections",
    "settings",
    "staticData",
    "pinData",
)


HTTP_OK = 200


def kube(*args: str) -> str:
    """Use only the pinned production context, with bounded read-only operations."""
    return (
        subprocess.check_output(
            ["kubectl", "--context", "Socrat", "--request-timeout=8s", *args],
            timeout=12,
            stderr=subprocess.DEVNULL,
        )
        .decode()
        .strip()
    )


def drain() -> None:
    """Check both ledgers; this is a point-in-time gate, not a workflow lock."""
    primary = kube(
        "-n",
        "postgres",
        "get",
        "cluster.postgresql.cnpg.io",
        "pg-common",
        "-o",
        "jsonpath={.status.currentPrimary}",
    )
    count = kube(
        "-n",
        "postgres",
        "exec",
        primary,
        "-c",
        "postgres",
        "--",
        "psql",
        "-XAt",
        "-d",
        "n8n",
        "-c",
        f'select count(*) from execution_entity where "workflowId"'
        f"='{WORKFLOW_ID}' and status in ('new','running','waiting')",
    )
    code = (
        "import os,psycopg\n"
        "with psycopg.connect(os.environ['SPI_POSTGRES_URL'],connect_timeout=3) as c:\n"
        " c.execute('set transaction read only')\n"
        ' print(c.execute("select (select count(*) from jobs where state not in'
        " ('complete','cancelled','dry_run','dead'))+(select count(*) from dispatch)"
        "+(select count(*) from workflow_wait_owner"
        " where phase in ('ready','waiting','running'))\").fetchone()[0])"
    )
    spi = kube(
        "-n",
        "automation",
        "exec",
        "deployment/spi-triage",
        "-c",
        "worker",
        "--",
        "python",
        "-c",
        code,
    )
    if (count, spi) != ("0", "0"):
        msg = "WORK_NOT_DRAINED"
        raise ValueError(msg)


def save(
    before: dict[str, object],
    service: dict[str, object],
    read: Callable[[], dict[str, object]],
    patch: Callable[[dict[str, object]], object],
    gate: Callable[[], None],
    *,
    apply: bool,
) -> dict[str, object]:
    """Never retry a write; verify the active graph, not merely the PATCH status."""
    current = read()
    if any(key not in current or current[key] != before[key] for key in FIELDS):
        msg = "PREIMAGE_DRIFT"
        raise ValueError(msg)
    body = forward(current, service)
    gate()
    if not apply:
        return {"validatedRevision": current["versionId"], "applied": False}
    patch(body)
    return verify(before, read(), service)


def native_request(
    client: APIRequest, method: str, body: object | None = None
) -> APIRequestResponse:
    """Send a single same-origin request and require the expected status."""
    response = client.fetch(
        URL, method=method, data=body, max_redirects=0, max_retries=0, timeout=10000
    )
    if response.status != HTTP_OK:
        msg = f"NATIVE_HTTP_{response.status}"
        raise RuntimeError(msg)
    return response


def main() -> None:
    """Require interactive SSO; do not import, print or persist browser credentials."""
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preimage", type=Path)
    parser.add_argument("--apply-revision", default=None)
    args = parser.parse_args()
    f = args.preimage
    if f.is_symlink() or f.stat().st_uid != os.getuid() or f.stat().st_mode & 0o077:
        msg = "PRIVATE_PREIMAGE_REQUIRED"
        raise ValueError(msg)
    data = f.read_bytes()
    if hashlib.sha256(data).hexdigest() != (f.parent / "sha256").read_text().split()[0]:
        msg = "PREIMAGE_HASH_MISMATCH"
        raise ValueError(msg)
    before = cast("dict[str, object]", json.loads(data)["before"])
    if args.apply_revision is not None and args.apply_revision != before["versionId"]:
        msg = "REVISION_NOT_APPROVED"
        raise ValueError(msg)
    svc = cast(
        "dict[str, object]",
        json.loads(kube("-n", "automation", "get", "svc", "spi-triage", "-o", "json")),
    )
    forward(before, svc)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(ORIGIN, wait_until="domcontentloaded")
        input("Complete normal n8n SSO in the temporary browser, then press Enter: ")

        def read() -> dict[str, object]:
            """Only a GET body represents the workflow for verification."""
            payload = cast("dict[str, object]", native_request(context.request, "GET").json())
            return cast("dict[str, object]", payload["data"])

        result = save(
            before,
            svc,
            read,
            lambda body: native_request(context.request, "PATCH", body),
            drain,
            apply=args.apply_revision is not None,
        )
        sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.stderr.write(
            f"Stopped ({type(exc).__name__}); inspect readback before any new attempt.\n"
        )
        sys.exit(1)
