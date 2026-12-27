"""Read-only comparison for an independent reviewer. Never approves a CSR."""

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from tools.private_api_dns.probe_csr import REGIONS
from tools.private_api_dns.probe_journal import read_slot, resume
from tools.private_api_dns.stage_leaf import BACKENDS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def pending_set(root: Path, get: "Callable[[str], Mapping[str, object]]") -> list[dict[str, str]]:
    """Return only validated public identifiers, from the exact objects checked by resume."""
    rows = []
    seen: set[str] = set()
    for region in REGIONS:
        name = f"socrat-api-readyz-{region}"
        stored = get(name)
        state = resume(root, region, {name: stored}.__getitem__)
        status = cast("Mapping[str, object]", stored.get("status", {}))
        if state != "pending-review" or status.get("conditions"):
            msg = "RECHECK_REGIONAL_STATUS"
            raise ValueError(msg)
        meta = cast("Mapping[str, str]", stored["metadata"])
        spec = cast("Mapping[str, str]", stored["spec"])
        req = x509.load_pem_x509_csr(base64.b64decode(spec["request"], validate=True))
        public = req.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        pin = hashlib.sha256(public).hexdigest()
        if pin in seen:
            msg = "REUSED_REGIONAL_KEY"
            raise ValueError(msg)
        seen.add(pin)
        rows.append(
            {
                "name": name,
                "uid": meta["uid"],
                "csr_der_sha256": hashlib.sha256(
                    req.public_bytes(serialization.Encoding.DER)
                ).hexdigest(),
                "spki_der_sha256": pin,
            }
        )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--backend", choices=BACKENDS, default="10.250.0.1")
    args = parser.parse_args()
    rows = pending_set(args.root, lambda name: read_slot(name, args.backend))
    json.dump(rows, sys.stdout, indent=2)
    sys.stdout.write("\n")
