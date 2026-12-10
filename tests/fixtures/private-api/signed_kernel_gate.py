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
import threading

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from kernel_expiry import PORT, nft, require_private_netns
from late_kernel_vote import TABLE, arm, admission, window
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.witness_round import WitnessRound
from tools.private_api_dns.signed_source_trial import admit_stage
from tools.private_api_dns.shadow import NAME, SITES
from selector_cas import create_marker, switch, held_transaction, reject_stale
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


def manager(site, generation, renew=False):
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}"
    )
    pins = json.loads(sys.stdin.readline(1024))
    tag = secrets.token_hex(8)
    bootstrap = secrets.token_hex(8)
    arm(tag, 14)
    nft(create_marker(bootstrap))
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
            initial = switch(bootstrap, tag)
            nft(initial)
            assert dig(PORT, expected=SITES[grant.site]) and dig(
                PORT, True, expected=SITES[grant.site]
            )
            if renew:
                samples = []
                stop = threading.Event()

                def sample():
                    while not stop.is_set():
                        samples.append(
                            (
                                boot_elapsed(),
                                dig(PORT, expected=SITES[site]),
                                dig(PORT, True, expected=SITES[site]),
                            )
                        )
                        stop.wait(0.1)

                worker = threading.Thread(target=sample, daemon=True)
                worker.start()
                try:
                    time.sleep(3)
                    next_tag = secrets.token_hex(8)
                    nft(window(next_tag, 16))
                    armed = boot_elapsed()
                    nxt = WitnessRound(
                        83, {k: bytes.fromhex(v) for k, v in pins.items()}, boot_elapsed
                    )
                    print(nxt.nonce, flush=True)
                    new_reports = json.loads(sys.stdin.readline(8192))
                    assert validate(nxt.nonce, reports).returncode != 0
                    assert validate(nxt.nonce, new_reports).stdout.strip() == site
                    for w, out in new_reports.items():
                        nxt.record(
                            w,
                            out["ready"],
                            base64.b64decode(out["signature"], validate=True),
                        )
                    new_grant = admit_stage(nxt, stage, readback)
                    if new_grant is None or new_grant.site != grant.site:
                        raise ValueError("NOT_A_SAME_SITE_RENEWAL")
                    with held_transaction(initial) as delayed:
                        nft(
                            switch(tag, next_tag)
                            + f"\ndelete element {TABLE} a_{tag} {{ {PORT} }}"
                        )

                        def chain():
                            return sp.check_output(
                                ["nft", "list", "chain", *TABLE.split(), "out"],
                                text=True,
                            )

                        before = chain()
                        assert "w_" + next_tag in before and "w_" + tag not in before
                        reject_stale(delayed, bootstrap)
                        # Counters can increase under probes; compare rule selectors, not counters.
                        after = chain()
                        assert "w_" + next_tag in after and "w_" + tag not in after
                        assert (
                            sp.run(
                                [
                                    "nft",
                                    "get",
                                    "element",
                                    *TABLE.split(),
                                    "a_" + tag,
                                    "{",
                                    str(PORT),
                                    "}",
                                ],
                                capture_output=True,
                            ).returncode
                            != 0
                        )
                    # Even a successful stale bit update no longer participates in output.
                    nft(admission(tag))
                    time.sleep(max(0, armed + 14 - boot_elapsed()))
                    old = sp.run(
                        [
                            "nft",
                            "get",
                            "element",
                            *TABLE.split(),
                            "w_" + tag,
                            "{",
                            str(PORT),
                            "}",
                        ],
                        capture_output=True,
                    )
                    assert old.returncode != 0
                    assert dig(PORT, expected=SITES[site]) and dig(
                        PORT, True, expected=SITES[site]
                    )
                finally:
                    stop.set()
                    worker.join(3)
                assert len(samples) > 10 and all(u and t for _, u, t in samples)
                time.sleep(max(0, armed + 16.5 - boot_elapsed()))
                nft(admission(tag))
                print(
                    f"{len(samples)} UDP/TCP pairs across renewal",
                    file=sys.stderr,
                    flush=True,
                )
            else:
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
        p.add_argument("--renew", action="store_true")
        a = p.parse_args()
        manager(a.stage_site, a.stage_generation, a.renew)
