"""Bounded Home rehearsal: separate signed evidence validation from timed nft window creation.

Verification never accepts an instruction, tag, duration, or even a bare
approval from the helper; only the original batch and the locally held
round recheck. A stale bit update, even a successful one, no longer
participates in the output chain after the reviewed switch.
"""

import argparse
import base64
import json
import secrets
import subprocess as sp
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from kernel_expiry import PORT, dig, nft, require_private_netns
from late_kernel_vote import TABLE, admission, arm, window
from selector_cas import create_marker, held_transaction, reject_stale, switch

from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.shadow import NAME, SITES
from tools.private_api_dns.signed_source_trial import admit_stage
from tools.private_api_dns.witness_round import WITNESS_QUORUM, WitnessRound
from tools.private_api_dns.witness_statement import statement

STDIN_MAX_BYTES = 8192
PIN_MAX_BYTES = 1024
REHEARSAL_GENERATION = 83
ARM_SECONDS = 14
RENEW_WINDOW_SECONDS = 16
SAMPLE_FLOOR = 10


def verifier() -> None:
    """Recheck one staged batch under dropped capabilities, approving nothing else.

    The nft read is a negative permission test in the trial namespace only.
    """
    fields = dict(
        line.split(":", 1)
        for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    assert all(int(fields[k], 16) == 0 for k in ("CapEff", "CapPrm", "CapBnd", "CapAmb"))
    assert int(fields["NoNewPrivs"]) == 1
    assert (
        sp.run(
            ["nft", "list", "table", "inet", "private_api_trial"],
            capture_output=True,
            check=False,
        ).returncode
        != 0
    )
    payload = json.loads(sys.stdin.readline(STDIN_MAX_BYTES))
    assert isinstance(payload, list)
    pins = cast("dict[str, str]", payload[0])
    nonce = cast("str", payload[1])
    reports = cast("dict[str, dict[str, object]]", payload[2])
    votes = dict.fromkeys(SITES, 0)
    for w, out in reports.items():
        signature = cast("str", out["signature"])
        ready = cast("dict[str, bool]", out["ready"])
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pins[w])).verify(
            base64.b64decode(signature, validate=True),
            statement(w, 83, nonce, ready),
        )
        for site in votes:
            votes[site] += int(cast("dict[str, bool]", out["ready"])[site])
    print(next((s for s, n in votes.items() if n >= WITNESS_QUORUM), "denied"))


def manager(site: str, generation: int, *, renew: bool = False) -> None:
    """Run one signed kernel gate rehearsal for the staged site."""
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    nft(
        f"add table {TABLE}\n"
        f"add chain {TABLE} out "
        "{ type filter hook output priority filter; policy accept; }"
    )
    pins = cast("dict[str, str]", json.loads(sys.stdin.readline(PIN_MAX_BYTES)))
    tag = secrets.token_hex(8)
    bootstrap = secrets.token_hex(8)
    arm(tag, ARM_SECONDS)
    nft(create_marker(bootstrap))
    r = WitnessRound(
        REHEARSAL_GENERATION,
        {k: bytes.fromhex(v) for k, v in pins.items()},
        boot_elapsed,
    )
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work) / "Corefile"
        stage = PORT + 1
        cfg.write_text(
            corefile(site, PORT)
            + f"""{NAME}:{stage} {{
 bind 127.0.0.1
 hosts {{
 {SITES[site]} {NAME}
 fallthrough
 }}
 template IN TXT {{
 answer "{NAME}. 0 IN TXT \\"{generation}\\""
 }}
}}
"""
        )

        def readback(port: int, kind: str) -> tuple[str, ...]:
            """Read the synthetic stage witness backs over the isolated listener."""
            return tuple(
                sp.check_output(
                    ["./stage_readback", str(port), kind], timeout=2, text=True
                ).splitlines()
            )

        p = sp.Popen(["coredns", "-conf", cfg], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        try:
            print(r.nonce, flush=True)
            reports = cast(
                "dict[str, dict[str, object]]",
                json.loads(sys.stdin.readline(STDIN_MAX_BYTES)),
            )
            assert not dig(PORT, expected=SITES[site])
            assert not dig(PORT, tcp=True, expected=SITES[site])

            def validate(nonce: str, batch: object) -> "sp.CompletedProcess[str]":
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
                    check=False,
                )

            partial = validate(r.nonce, {"home": reports["home"]})
            assert partial.returncode == 0
            assert partial.stdout.strip() == "denied"
            assert not dig(PORT, expected=SITES[site])
            assert not dig(PORT, tcp=True, expected=SITES[site])
            assert validate(secrets.token_hex(32), reports).returncode != 0
            assert not dig(PORT, expected=SITES[site])
            assert not dig(PORT, tcp=True, expected=SITES[site])
            fresh = validate(r.nonce, reports)
            assert fresh.returncode == 0
            assert fresh.stdout.strip() in SITES
            for w, out in reports.items():
                r.record(
                    w,
                    cast("dict[str, bool]", out["ready"]),
                    base64.b64decode(cast("str", out["signature"]), validate=True),
                )
            try:
                grant = admit_stage(r, stage, readback)
            except ValueError as exc:
                if str(exc) != "STAGE_GENERATION_MISMATCH":
                    raise
                grant = None
            if grant is None:
                assert not dig(PORT, expected=SITES[site])
                assert not dig(PORT, tcp=True, expected=SITES[site])
                print("stage rejected", flush=True)
                return
            if grant.site != fresh.stdout.strip():
                msg = "VERIFIER_SITE_MISMATCH"
                raise RuntimeError(msg)
            initial = switch(bootstrap, tag)
            nft(initial)
            assert dig(PORT, expected=SITES[grant.site])
            assert dig(PORT, tcp=True, expected=SITES[grant.site])
            if renew:
                samples: list[tuple[float, bool, bool]] = []
                stop = threading.Event()

                def sample() -> None:
                    """Continuously sample both wire protocols during the renewal."""
                    while not stop.is_set():
                        samples.append(
                            (
                                boot_elapsed(),
                                dig(PORT, expected=SITES[site]),
                                dig(PORT, tcp=True, expected=SITES[site]),
                            )
                        )
                        stop.wait(0.1)

                worker = threading.Thread(target=sample, daemon=True)
                worker.start()
                try:
                    time.sleep(3)
                    next_tag = secrets.token_hex(8)
                    nft(window(next_tag, RENEW_WINDOW_SECONDS))
                    armed = boot_elapsed()
                    nxt = WitnessRound(
                        REHEARSAL_GENERATION,
                        {k: bytes.fromhex(v) for k, v in pins.items()},
                        boot_elapsed,
                    )
                    print(nxt.nonce, flush=True)
                    new_reports = cast(
                        "dict[str, dict[str, object]]",
                        json.loads(sys.stdin.readline(STDIN_MAX_BYTES)),
                    )
                    assert validate(nxt.nonce, reports).returncode != 0
                    assert validate(nxt.nonce, new_reports).stdout.strip() == site
                    for w, out in new_reports.items():
                        nxt.record(
                            w,
                            cast("dict[str, bool]", out["ready"]),
                            base64.b64decode(cast("str", out["signature"]), validate=True),
                        )
                    new_grant = admit_stage(nxt, stage, readback)
                    if new_grant is None or new_grant.site != grant.site:
                        msg = "NOT_A_SAME_SITE_RENEWAL"
                        raise ValueError(msg)
                    with held_transaction(initial) as delayed:
                        nft(
                            switch(tag, next_tag) + f"\ndelete element {TABLE} a_{tag} {{ {PORT} }}"
                        )

                        def chain() -> str:
                            """Render the output chain rules without counters.

                            Counters can increase under probes, so the reviewer
                            compares rule selectors, not counters.
                            """
                            return sp.check_output(
                                ["nft", "list", "chain", *TABLE.split(), "out"],
                                text=True,
                            )

                        before = chain()
                        assert "w_" + next_tag in before
                        assert "w_" + tag not in before
                        reject_stale(delayed, bootstrap)
                        after = chain()
                        assert "w_" + next_tag in after
                        assert "w_" + tag not in after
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
                                check=False,
                            ).returncode
                            != 0
                        )
                    nft(admission(tag))
                    time.sleep(max(0, armed + ARM_SECONDS - boot_elapsed()))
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
                        check=False,
                    )
                    assert old.returncode != 0
                    assert dig(PORT, expected=SITES[site])
                    assert dig(PORT, tcp=True, expected=SITES[site])
                finally:
                    stop.set()
                    worker.join(3)
                assert len(samples) > SAMPLE_FLOOR
                assert all(u and t for _, u, t in samples)
                time.sleep(max(0, armed + RENEW_WINDOW_SECONDS + 0.5 - boot_elapsed()))
                nft(admission(tag))
                print(
                    f"{len(samples)} UDP/TCP pairs across renewal",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                time.sleep(ARM_SECONDS)
            assert not dig(PORT, expected=SITES[grant.site])
            assert not dig(PORT, tcp=True, expected=SITES[grant.site])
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
        manager(a.stage_site, a.stage_generation, renew=a.renew)
