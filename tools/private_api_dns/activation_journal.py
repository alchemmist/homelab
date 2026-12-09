"""Operator-side activation transaction. No signer, remote executor or reload policy."""

import base64
import fcntl
import hashlib
import json
import os
import secrets
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from tools.private_api_dns.probe_journal import persist, private_dir, resume


SLOTS = ("socrat-0", "socrat-1", "socrat-5")


def reconcile(root, region, get, active_der, observe, now=lambda: datetime.now(UTC)):
    """observe is a trusted generation-specific wire witness, NOT generic HAProxy stats.

    This readback transaction does not launch or replay a reload. observe must bind a
    fresh challenge to the live proxy generation, perform fingerprint-attested checks
    on all slots and return their verified DER digests. Never infer them from the PEM.
    """
    private_dir(root)
    from tools.private_api_dns.probe_csr import REGIONS

    if region not in REGIONS:
        raise ValueError("INVALID_REGION")
    slot = root / region
    private_dir(slot)
    fd = os.open(slot, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        captured = {}

        def read(name):
            value = get(name)
            captured.update(value)
            return value

        state = resume(root, region, read)
        if state != "issued-needs-chain-expiry-and-wire-verification":
            if (slot / "accepted.json").exists():
                raise ValueError("ISSUANCE_STATE_DRIFT")
            return state
        cert = x509.load_pem_x509_certificate(
            base64.b64decode(captured["status"]["certificate"], validate=True)
        )
        leaf = cert.fingerprint(hashes.SHA256()).hex()
        identity = {
            "region": region,
            "uid": captured["metadata"]["uid"],
            "request_sha256": hashlib.sha256(
                (slot / "request.pem").read_bytes()
            ).hexdigest(),
            "der_sha256": leaf,
        }

        def check_time():
            if (
                not cert.not_valid_before_utc
                <= now()
                < cert.not_valid_after_utc - timedelta(seconds=60)
            ):
                raise ValueError("LEAF_OUTSIDE_ACTIVATION_WINDOW")

        check_time()
        receipt = slot / "accepted.json"
        if receipt.exists():
            saved = json.loads(receipt.read_bytes())
            if saved["identity"] != identity:
                raise ValueError("RECEIPT_IDENTITY_DRIFT")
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
            or proof.get("slots") != {s: leaf for s in SLOTS}
        ):
            raise ValueError("WIRE_PROOF_MISMATCH")
        if active_der() != leaf:
            raise ValueError("STAGED_LEAF_CHANGED")
        current = get(captured["metadata"]["name"])
        from tools.private_api_dns.probe_slot import inspect

        if (
            inspect(
                region, (slot / "request.pem").read_bytes(), current, identity["uid"]
            )
            != state
            or current["status"]["certificate"] != captured["status"]["certificate"]
        ):
            raise ValueError("ISSUANCE_STATE_DRIFT")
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
