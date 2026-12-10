"""Offline signed selector preparation; no nft or network privileges."""

import tempfile
from pathlib import Path

from address_selector_race import signed_batch, start_bound_round
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_round import WitnessRound, statement


def main():
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: key.public_key().public_bytes_raw() for w, key in keys.items()}
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)

        def prepare(gen, site, staged, epoch, now, voters):
            round_ = WitnessRound(gen, pins, lambda: 10)
            ready = {s: s == site for s in SITES}
            for w in voters:
                sig = keys[w].sign(statement(w, gen, round_.nonce, ready))
                round_.record(w, ready, sig)

            def query(_, kind):
                return (f'"{gen}"',) if kind == "TXT" else (SITES[staged],)

            return signed_batch(round_, 12345, query, root, epoch, "0" * 16, "1" * 16, lambda: now)

        both = ("home", "moscow")
        for args, error in [
            ((83, "home", "home", 1, 10, both[:1]), "NO_STAGED_QUORUM"),
            ((83, "home", "moscow", 1, 10, both), "NO_STAGED_QUORUM"),
            ((83, "home", "home", 1, 70, both), "EXPIRED_AFTER_RESERVATION"),
        ]:
            try:
                prepare(*args)
            except ValueError as exc:
                assert str(exc) == error
            else:
                raise AssertionError(error)
        assert (root / "mark-00000001").exists()
        for gen, site, ip in [(83, "home", "127.0.0.2"), (84, "moscow", "127.0.0.3")]:
            batch = prepare(gen, site, site, gen, 11, both)
            assert batch.count(f"ct mark set {gen} dnat ip to {ip}:") == 2

        for epoch, late in [(85, False), (86, True)]:
            previous = "2" * 16
            armed = []
            now = [100]

            def apply(script):
                armed.append(script)
                now[0] += 5

            nonce, record, finish = start_bound_round(
                previous, root, epoch, epoch, pins, lambda: now[0], apply
            )
            target = armed[0].split(" w_", 1)[1][:16]
            assert armed[0].count("create set ") == 2
            ready = {s: s == "moscow" for s in SITES}
            for w in both:
                record(w, ready, keys[w].sign(statement(w, epoch, nonce, ready)))
            now[0] = 160 if late else 159

            def readback(_, kind):
                return (f'"{epoch}"',) if kind == "TXT" else (SITES["moscow"],)

            try:
                batch = finish(12345, readback)
            except ValueError as exc:
                assert late and str(exc) == "PREARM_WINDOW_EXPIRED"
            else:
                assert not late and f"owner_{previous}" in batch
                assert f"@w_{target}" in batch and f"@a_{target}" in batch
            assert (root / f"mark-{epoch:08x}").exists()


if __name__ == "__main__":
    main()
