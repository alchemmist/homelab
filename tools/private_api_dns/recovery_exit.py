"""Commit a recovery exit only after fresh, trusted successor wire evidence."""

import fcntl
import hashlib
import json
import os
import secrets
import ssl
import tempfile
from pathlib import Path

if __package__:
    from .recovery_selection import check, private
else:
    from recovery_selection import check, private


def promote(root, region, expected_pin, candidate_digest, observe):
    """observe must run a trusted bounded proxy trial on the exact candidate path."""
    private(root, True)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pin = root / "recovery-selection.json"
        private(pin)
        raw = pin.read_bytes()
        saved = json.loads(raw)
        if (
            hashlib.sha256(raw).hexdigest() != expected_pin
            or set(saved) != {"region", "rejected", "selected"}
            or saved["region"] != region
        ):
            raise ValueError("RECOVERY_PIN_CONFLICT")
        active = root / "readyz-client.pem"
        private(active)
        if hashlib.sha256(active.read_bytes()).hexdigest() != saved["selected"]:
            raise ValueError("RECOVERY_NOT_RESTORED")
        candidate = root / "exit-candidate.pem"
        private(candidate)
        data = candidate.read_bytes()
        if (
            hashlib.sha256(data).hexdigest() != candidate_digest
            or candidate_digest != saved["rejected"]
            or candidate_digest == saved["selected"]
        ):
            raise ValueError("CANDIDATE_CHANGED")
        leaf = hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(
                data.split(b"-----END CERTIFICATE-----", 1)[0].decode()
                + "-----END CERTIFICATE-----"
            )
        ).hexdigest()
        check(candidate, root / "cluster-ca.pem", root / "client-ca.pem", region)
        nonce = secrets.token_hex(16)
        proof = observe(region, candidate, leaf, nonce)
        if (
            not proof
            or proof.get("challenge") != nonce
            or not isinstance(proof.get("generation"), str)
            or not proof["generation"]
            or proof.get("slots")
            != {s: leaf for s in ("socrat-0", "socrat-1", "socrat-5")}
        ):
            raise ValueError("EXIT_NOT_ATTESTED")
        if candidate.read_bytes() != data or pin.read_bytes() != raw:
            raise ValueError("EXIT_STATE_CHANGED")
        # Publish immutable bytes before the single atomic decision point. A crash
        # before replacement leaves recovery authoritative; afterwards startup resumes.
        target = root / f"accepted-{candidate_digest}.pem"
        with tempfile.NamedTemporaryFile(dir=root) as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            try:
                os.link(f.name, target)
            except FileExistsError:
                private(target)
                if target.read_bytes() != data:
                    raise ValueError("ACCEPTED_BUNDLE_CONFLICT")
            os.fsync(fd)
        decision = {
            "mode": "accepted",
            "region": region,
            "selected": candidate_digest,
            "rejected": saved["selected"],
            "previous_pin_sha256": expected_pin,
            "generation": proof["generation"],
            "challenge": nonce,
            "leaf": leaf,
        }
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            next_pin = Path(tmp) / "selection"
            fd2 = os.open(next_pin, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd2, "wb") as f:
                f.write(json.dumps(decision, sort_keys=True).encode())
                f.flush()
                os.fsync(f.fileno())
            os.replace(next_pin, pin)
            os.fsync(fd)
        return candidate_digest
    finally:
        os.close(fd)
