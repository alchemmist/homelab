"""Operator-side activation transaction. No signer, remote executor or reload policy."""

import base64
import fcntl
import hashlib
import json
import os
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from tools.private_api_dns.probe_csr import REGIONS
from tools.private_api_dns.probe_journal import persist, private_dir, resume
from tools.private_api_dns.probe_slot import inspect

SLOTS = ("socrat-0", "socrat-1", "socrat-5")
SECOND_MARGIN = timedelta(seconds=60)


def reconcile(
    root: Path,
    region: str,
    get: "Callable[[str], Mapping[str, object]]",
    active_der: "Callable[[], str]",
    observe: "Callable[[str, str, str], Mapping[str, object] | None]",
    now: "Callable[[], datetime]" = lambda: datetime.now(UTC),
) -> str:
    """Observe is a trusted generation-specific wire witness, NOT generic HAProxy stats.

    This readback transaction does not launch or replay a reload. observe must bind a
    fresh challenge to the live proxy generation, perform fingerprint-attested checks
    on all slots and return their verified DER digests. Never infer them from the PEM.
    """
    private_dir(root)

    if region not in REGIONS:
        msg = "INVALID_REGION"
        raise ValueError(msg)
    slot = root / region
    private_dir(slot)
    fd = os.open(slot, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        captured: dict[str, object] = {}

        def read(name: str) -> "Mapping[str, object]":
            value = get(name)
            captured.update(value)
            return value

        state = resume(root, region, read)
        if state != "issued-needs-chain-expiry-and-wire-verification":
            if (slot / "accepted.json").exists():
                msg = "ISSUANCE_STATE_DRIFT"
                raise ValueError(msg)
            return state
        status = cast("Mapping[str, object]", captured["status"])
        cert = x509.load_pem_x509_certificate(
            base64.b64decode(cast("str", status["certificate"]), validate=True)
        )
        leaf = cert.fingerprint(hashes.SHA256()).hex()
        identity = {
            "region": region,
            "uid": cast("Mapping[str, object]", captured["metadata"])["uid"],
            "request_sha256": hashlib.sha256((slot / "request.pem").read_bytes()).hexdigest(),
            "der_sha256": leaf,
        }

        def check_time() -> None:
            """Refuse any leaf outside the activation window."""
            if not cert.not_valid_before_utc <= now() < cert.not_valid_after_utc - SECOND_MARGIN:
                msg = "LEAF_OUTSIDE_ACTIVATION_WINDOW"
                raise ValueError(msg)

        check_time()
        receipt = slot / "accepted.json"
        if receipt.exists():
            saved = json.loads(receipt.read_bytes())
            if saved["identity"] != identity:
                msg = "RECEIPT_IDENTITY_DRIFT"
                raise ValueError(msg)
            return "previously-accepted-not-current-health"
        if active_der() != leaf:
            return "issued-not-staged"
        nonce = secrets.token_hex(16)
        proof = observe(region, leaf, nonce)
        if not proof:
            return "staged-awaiting-wire-proof"
        if (
            proof.get("challenge") != nonce
            or not isinstance(proof.get("generation"), str)
            or not proof["generation"]
            or proof.get("slots") != dict.fromkeys(SLOTS, leaf)
        ):
            msg = "WIRE_PROOF_MISMATCH"
            raise ValueError(msg)
        if active_der() != leaf:
            msg = "STAGED_LEAF_CHANGED"
            raise ValueError(msg)
        current = get(cast("str", cast("Mapping[str, object]", captured["metadata"])["name"]))
        if (
            inspect(
                region, (slot / "request.pem").read_bytes(), current, cast("str", identity["uid"])
            )
            != state
            or cast("Mapping[str, object]", current["status"])["certificate"]
            != status["certificate"]
        ):
            msg = "ISSUANCE_STATE_DRIFT"
            raise ValueError(msg)
        check_time()
        persist(
            receipt,
            json.dumps(
                {
                    "identity": identity,
                    "challenge": nonce,
                    "generation": proof["generation"],
                    "slots": proof["slots"],
                    "accepted_at": now().isoformat(),
                },
                sort_keys=True,
            ).encode(),
        )
        return "accepted"
    finally:
        os.close(fd)
