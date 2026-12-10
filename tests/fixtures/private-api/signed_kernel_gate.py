"""Bounded Home rehearsal: separate signed evidence validation from timed nft window creation."""

import base64
import json
from pathlib import Path
import secrets
import subprocess as sp
import sys
import tempfile
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from kernel_expiry import PORT, nft, require_private_netns
from late_kernel_vote import TABLE, arm, admission, check
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.witness_round import WitnessRound
from tools.private_api_dns.witness_statement import statement


def verifier():
    fields = dict(
        line.split(":", 1)
        for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    assert (
        all(int(fields[k], 16) == 0 for k in ("CapEff", "CapPrm", "CapBnd", "CapAmb"))
        and int(fields["NoNewPrivs"]) == 1
    )
    # Negative permission test in the trial namespace only.
    assert (
        sp.run(
            ["nft", "list", "table", "inet", "private_api_trial"], capture_output=True
        ).returncode
        != 0
    )
    pins, nonce, reports = json.loads(sys.stdin.readline(8192))
    votes = 0
    for w, out in reports.items():
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pins[w])).verify(
            base64.b64decode(out["signature"], validate=True),
            statement(w, 83, nonce, out["ready"]),
        )
        votes += int(out["ready"]["home"])
    print("confirmed" if votes >= 2 else "denied")


def manager():
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}"
    )
    pins = json.loads(sys.stdin.readline(1024))
    tag = secrets.token_hex(8)
    arm(tag, 14)
    r = WitnessRound(83, {k: bytes.fromhex(v) for k, v in pins.items()}, boot_elapsed)
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work) / "Corefile"
        cfg.write_text(corefile("home", PORT))
        p = sp.Popen(["coredns", "-conf", cfg], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        try:
            print(r.nonce, flush=True)
            reports = json.loads(sys.stdin.readline(8192))
            check(False)

            def validate(nonce, batch):
                return sp.run(
                    [
                        "setpriv",
                        "--no-new-privs",
                        "--bounding-set=-all",
                        "--inh-caps=-all",
                        "--ambient-caps=-all",
                        sys.executable,
                        __file__,
                        "--verify",
                    ],
                    input=json.dumps([pins, nonce, batch]),
                    capture_output=True,
                    text=True,
                    timeout=3,
                )

            partial = validate(r.nonce, {"home": reports["home"]})
            assert partial.returncode == 0 and partial.stdout.strip() == "denied"
            check(False)
            assert validate(secrets.token_hex(32), reports).returncode != 0
            check(False)
            fresh = validate(r.nonce, reports)
            assert fresh.returncode == 0 and fresh.stdout.strip() == "confirmed"
            # Never accept an instruction, tag, duration, or even a bare approval
            # from the helper. Recheck the original batch and locally held round.
            for w, out in reports.items():
                r.record(
                    w, out["ready"], base64.b64decode(out["signature"], validate=True)
                )
            assert r.finish(83, ("10.250.0.1",)) is not None
            nft(admission(tag))
            check(True)
            time.sleep(14)
            check(False)
            assert p.poll() is None
            print("signed kernel gate expired", flush=True)
        finally:
            p.terminate()
            p.wait(timeout=4)


if __name__ == "__main__":
    if sys.argv[1:] == ["--verify"]:
        verifier()
    else:
        manager()
