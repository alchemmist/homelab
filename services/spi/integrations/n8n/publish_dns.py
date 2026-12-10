"""Publish the Git-derived SPI URL migration using an operator's fresh native OIDC login."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from dns_save_request import forward
from plan_service_dns import WORKFLOW_ID
from verify_service_dns import verify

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


def kube(*args):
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


def drain():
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
        f"select count(*) from execution_entity where \"workflowId\"='{WORKFLOW_ID}' and status in ('new','running','waiting')",
    )
    code = """import os,psycopg
with psycopg.connect(os.environ['SPI_POSTGRES_URL'],connect_timeout=3) as c:
 c.execute('set transaction read only')
 print(c.execute("select (select count(*) from jobs where state not in ('complete','cancelled','dry_run','dead'))+(select count(*) from dispatch)+(select count(*) from workflow_wait_owner where phase in ('ready','waiting','running'))").fetchone()[0])"""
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
        raise ValueError("WORK_NOT_DRAINED")


def save(before, service, read, patch, gate, *, apply):
    """Never retry a write; verify the active graph, not merely the PATCH status."""
    current = read()
    if any(key not in current or current[key] != before[key] for key in FIELDS):
        raise ValueError("PREIMAGE_DRIFT")
    body = forward(current, service)
    gate()
    if not apply:
        return {"validatedRevision": current["versionId"], "applied": False}
    patch(body)
    return verify(before, read(), service)


def main():
    """Require interactive SSO; do not import, print or persist browser credentials."""
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preimage", type=Path)
    parser.add_argument("--apply-revision", default=None)
    args = parser.parse_args()
    f = args.preimage
    if f.is_symlink() or f.stat().st_uid != os.getuid() or f.stat().st_mode & 0o077:
        raise ValueError("PRIVATE_PREIMAGE_REQUIRED")
    data = f.read_bytes()
    if hashlib.sha256(data).hexdigest() != (f.parent / "sha256").read_text().split()[0]:
        raise ValueError("PREIMAGE_HASH_MISMATCH")
    before = json.loads(data)["before"]
    if args.apply_revision is not None and args.apply_revision != before["versionId"]:
        raise ValueError("REVISION_NOT_APPROVED")
    svc = json.loads(kube("-n", "automation", "get", "svc", "spi-triage", "-o", "json"))
    forward(before, svc)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(ORIGIN, wait_until="domcontentloaded")
        input("Complete normal n8n SSO in the temporary browser, then press Enter: ")

        def request(method, body=None):
            response = context.request.fetch(
                URL,
                method=method,
                data=body,
                max_redirects=0,
                max_retries=0,
                timeout=10000,
            )
            if response.status != 200:
                raise RuntimeError(f"NATIVE_HTTP_{response.status}")
            return response.json()["data"] if method == "GET" else None

        result = save(
            before,
            svc,
            lambda: request("GET"),
            lambda body: request("PATCH", body),
            drain,
            apply=args.apply_revision is not None,
        )
        print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            f"Stopped ({type(exc).__name__}); inspect readback before any new attempt.",
            file=sys.stderr,
        )
        sys.exit(1)
