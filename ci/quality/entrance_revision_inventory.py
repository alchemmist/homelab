"""Read public issuance evidence for the hosted witness; never query Secrets."""

import argparse
import base64
import hashlib
import json
import re
import ssl
from pathlib import Path
from typing import cast

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import CATALOG

KUBE = ["kubectl", "--context=Socrat", "--request-timeout=12s", "-n", "public-entry-private"]
KUBE_TIMEOUT = 15
NOT_UNIQUELY_READY = "Certificate revision is not uniquely ready"
CHANGED_COHORT = "Changed cohort"
NOT_ADVANCED = "Fleet renewal not yet observed"
WIRE_MISMATCH = "Wire leaves do not match the issued inventory"
OVERLAPPING_SAN = "Overlapping SAN ownership"
UNEXPECTED_INVENTORY = "Unexpected managed SAN inventory"


def ready(record: "dict[str, object]") -> bool:
    """Report whether every status condition of a record is Ready/True."""
    status = cast("dict[str, object]", record["status"])
    conditions = cast("list[dict[str, object]]", status["conditions"])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conditions)


def inventory(
    certs: "list[object]", requests: "list[object]", names: "set[str]"
) -> "dict[str, dict[str, object]]":
    """Require each managed name to have one uniquely ready certificate revision."""
    result: dict[str, dict[str, object]] = {}
    for c in certs:
        cert = cast("dict[str, object]", c)
        uid = cast("dict[str, object]", cert["metadata"])["uid"]
        revision = cast("dict[str, object]", cert["status"])["revision"]
        matches = []
        for r in requests:
            record = cast("dict[str, object]", r)
            metadata = cast("dict[str, object]", record["metadata"])
            owned = any(
                owner.get("controller") and owner["uid"] == uid and owner["kind"] == "Certificate"
                for owner in cast("list[dict[str, object]]", metadata.get("ownerReferences", []))
            )
            annotations = cast("dict[str, object]", metadata["annotations"])
            if owned and annotations.get("cert-manager.io/certificate-revision") == str(revision):
                matches.append(r)
        if not ready(cert) or len(matches) != 1 or not ready(cast("dict[str, object]", matches[0])):
            raise ValueError(NOT_UNIQUELY_READY)
        certificate = cast("dict[str, object]", matches[0])["status"]
        pem = (
            base64.b64decode(
                cast("str", cast("dict[str, object]", certificate)["certificate"]), validate=True
            )
            .decode("ascii")
            .split("-----END CERTIFICATE-----", 1)[0]
            + "-----END CERTIFICATE-----"
        )
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
        for host in cast("list[object]", cast("dict[str, object]", cert["spec"])["dnsNames"]):
            if host in result:
                raise ValueError(OVERLAPPING_SAN)
            result[cast("str", host)] = {"uid": uid, "revision": revision, "leaf": digest}
    if set(result) != names:
        raise ValueError(UNEXPECTED_INVENTORY)
    return result


def advanced(before: "dict[str, dict[str, object]]", after: "dict[str, dict[str, object]]") -> bool:
    """Report whether the same cohort advanced under the same UIDs."""
    if set(before) != set(after):
        raise ValueError(CHANGED_COHORT)
    return all(
        before[host]["uid"] == value["uid"]
        and cast("int", before[host]["revision"]) < cast("int", value["revision"])
        and before[host]["leaf"] != value["leaf"]
        for host, value in after.items()
    )


def wire_matches(issued: "dict[str, dict[str, object]]", report: object) -> bool:
    """Join independent wire evidence to issued leaves; changed alone is insufficient."""
    rows = (
        cast("dict[str, object]", report).get("publicLeaves") if isinstance(report, dict) else None
    )
    if not issued or not isinstance(rows, dict) or set(rows) != set(issued):
        return False
    return all(
        isinstance(row, dict)
        and set(row) == {"home", "nl", "moscow"}
        and re.fullmatch(r"[0-9a-f]{64}", cast("str", issued[cast("str", name)]["leaf"]))
        and all(value == issued[cast("str", name)]["leaf"] for value in row.values())
        for name, row in cast("dict[object, object]", rows).items()
    )


def main() -> None:
    """Render the public issuance inventory for the hosted witness."""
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
    parser.add_argument(
        "--wire-report",
        type=Path,
        help="Require exact public leaves at all three sites",
    )
    args = parser.parse_args()

    def get(resource: str) -> "list[object]":
        listing = json.loads(
            command([*KUBE, "get", resource, "-o", "json"], timeout=KUBE_TIMEOUT).stdout
        )
        return cast("list[object]", listing["items"])

    catalog = cast("dict[str, object]", yaml.safe_load(CATALOG.read_text()))
    hosts = cast("dict[str, dict[str, dict[str, object]]]", catalog["hosts"])
    names = {
        host
        for rows in hosts.values()
        for host, r in rows.items()
        if r["dns"] == "managed"
    }
    data = inventory(
        get("certificates.cert-manager.io"), get("certificaterequests.cert-manager.io"), names
    )
    if args.previous and not advanced(
        cast("dict[str, dict[str, object]]", json.loads(args.previous.read_text())), data
    ):
        raise SystemExit(NOT_ADVANCED)
    if args.wire_report and not wire_matches(data, json.loads(args.wire_report.read_text())):
        raise SystemExit(WIRE_MISMATCH)
    print(
        json.dumps({h: v["leaf"] for h, v in data.items()} if args.leaves else data, sort_keys=True)
    )


if __name__ == "__main__":
    main()
