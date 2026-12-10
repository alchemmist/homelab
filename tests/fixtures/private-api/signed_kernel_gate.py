"""Bounded Home rehearsal: separate signed evidence validation from timed nft window creation."""

import argparse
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
from late_kernel_vote import TABLE, arm, admission
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.witness_round import WitnessRound
from tools.private_api_dns.signed_source_trial import admit_stage
from tools.private_api_dns.shadow import NAME, SITES
from kernel_expiry import dig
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
    votes = dict.fromkeys(SITES, 0)
    for w, out in reports.items():
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pins[w])).verify(
            base64.b64decode(out["signature"], validate=True),
            statement(w, 83, nonce, out["ready"]),
        )
        for site in votes:
            votes[site] += int(out["ready"][site])
    print(next((s for s, n in votes.items() if n >= 2), "denied"))


def manager(site, generation):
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
        stage = PORT + 1
        cfg.write_text(
            corefile(site, PORT)
            + f'''{NAME}:{stage} {{
 bind 127.0.0.1
 hosts {{
 {SITES[site]} {NAME}
 fallthrough
 }}
 template IN TXT {{
 answer "{NAME}. 0 IN TXT \\"{generation}\\""
 }}
}}
'''
        )

        def readback(port, kind):
            return tuple(
                sp.check_output(
                    ["./stage_readback", str(port), kind], timeout=2, text=True
                ).splitlines()
            )

        p = sp.Popen(["coredns", "-conf", cfg], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        try:
            print(r.nonce, flush=True)
            reports = json.loads(sys.stdin.readline(8192))
            assert not dig(PORT, expected=SITES[site]) and not dig(
                PORT, True, expected=SITES[site]
            )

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
            assert not dig(PORT, expected=SITES[site]) and not dig(
                PORT, True, expected=SITES[site]
            )
            assert validate(secrets.token_hex(32), reports).returncode != 0
            assert not dig(PORT, expected=SITES[site]) and not dig(
                PORT, True, expected=SITES[site]
            )
            fresh = validate(r.nonce, reports)
            assert fresh.returncode == 0 and fresh.stdout.strip() in SITES
            # Never accept an instruction, tag, duration, or even a bare approval
            # from the helper. Recheck the original batch and locally held round.
            for w, out in reports.items():
                r.record(
                    w, out["ready"], base64.b64decode(out["signature"], validate=True)
                )
            try:
                grant = admit_stage(r, stage, readback)
            except ValueError as exc:
                if str(exc) != "STAGE_GENERATION_MISMATCH":
                    raise
                grant = None
            if grant is None:
                assert not dig(PORT, expected=SITES[site]) and not dig(
                    PORT, True, expected=SITES[site]
                )
                print("stage rejected", flush=True)
                return
            if grant.site != fresh.stdout.strip():
                raise RuntimeError("VERIFIER_SITE_MISMATCH")
            nft(admission(tag))
            assert dig(PORT, expected=SITES[grant.site]) and dig(
                PORT, True, expected=SITES[grant.site]
            )
            time.sleep(14)
            assert not dig(PORT, expected=SITES[grant.site]) and not dig(
                PORT, True, expected=SITES[grant.site]
            )
            assert p.poll() is None
            print("signed kernel gate expired", flush=True)
        finally:
            p.terminate()
            p.wait(timeout=4)


if __name__ == "__main__":
    if sys.argv[1:] == ["--verify"]:
        verifier()
    else:
        p = argparse.ArgumentParser()
        p.add_argument("--stage-site", choices=SITES, required=True)
        p.add_argument("--stage-generation", type=int, required=True)
        a = p.parse_args()
        manager(a.stage_site, a.stage_generation)
