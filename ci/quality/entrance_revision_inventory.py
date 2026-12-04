"""Read public issuance evidence for the hosted witness; never query Secrets."""

import argparse
import base64
import hashlib
import json
import re
import ssl
import subprocess
from pathlib import Path

import yaml

from ci.quality.public_web_catalog import CATALOG


def ready(obj):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in obj["status"]["conditions"])


def inventory(certs, requests, names):
    result = {}
    for c in certs:
        uid = c["metadata"]["uid"]
        revision = c["status"]["revision"]
        matches = [
            r
            for r in requests
            if any(
                o.get("controller") and o["uid"] == uid and o["kind"] == "Certificate"
                for o in r["metadata"].get("ownerReferences", [])
            )
            and r["metadata"]["annotations"].get("cert-manager.io/certificate-revision")
            == str(revision)
        ]
        if not ready(c) or len(matches) != 1 or not ready(matches[0]):
            raise ValueError("Certificate revision is not uniquely ready")
        pem = (
            base64.b64decode(matches[0]["status"]["certificate"], validate=True)
            .decode("ascii")
            .split("-----END CERTIFICATE-----", 1)[0]
            + "-----END CERTIFICATE-----"
        )
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
        for host in c["spec"]["dnsNames"]:
            if host in result:
                raise ValueError("Overlapping SAN ownership")
            result[host] = {"uid": uid, "revision": revision, "leaf": digest}
    if set(result) != names:
        raise ValueError("Unexpected managed SAN inventory")
    return result


def advanced(before, after):
    if set(before) != set(after):
        raise ValueError("Changed cohort")
    return all(
        before[h]["uid"] == v["uid"]
        and before[h]["revision"] < v["revision"]
        and before[h]["leaf"] != v["leaf"]
        for h, v in after.items()
    )


def wire_matches(issued, report):
    """Join independent wire evidence to issued leaves; changed alone is insufficient."""
    rows = report.get("publicLeaves") if isinstance(report, dict) else None
    if not issued or not isinstance(rows, dict) or set(rows) != set(issued):
        return False
    return all(
        isinstance(row, dict)
        and set(row) == {"home", "nl", "moscow"}
        and re.fullmatch(r"[0-9a-f]{64}", issued[name]["leaf"])
        and all(value == issued[name]["leaf"] for value in row.values())
        for name, row in rows.items()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--previous",
        type=Path,
        help="Require every name to have advanced under the same Certificate UID",
    )
    parser.add_argument(
        "--leaves",
        action="store_true",
        help="Emit only public fingerprints for the hosted observer",
    )
    parser.add_argument("--wire-report", type=Path, help="Require exact public leaves at all three sites")
    args = parser.parse_args()

    def get(resource):
        return json.loads(
            subprocess.check_output(
                [
                    "kubectl",
                    "--context=Socrat",
                    "--request-timeout=12s",
                    "-n",
                    "public-entry-private",
                    "get",
                    resource,
                    "-o",
                    "json",
                ]
            )
        )["items"]

    names = {
        h
        for rows in yaml.safe_load(CATALOG.read_text())["hosts"].values()
        for h, r in rows.items()
        if r["dns"] == "managed"
    }
    data = inventory(
        get("certificates.cert-manager.io"), get("certificaterequests.cert-manager.io"), names
    )
    if args.previous and not advanced(json.loads(args.previous.read_text()), data):
        raise SystemExit("Fleet renewal not yet observed")
    if args.wire_report and not wire_matches(data, json.loads(args.wire_report.read_text())):
        raise SystemExit("Wire leaves do not match the issued inventory")
    print(
        json.dumps({h: v["leaf"] for h, v in data.items()} if args.leaves else data, sort_keys=True)
    )


if __name__ == "__main__":
    main()
