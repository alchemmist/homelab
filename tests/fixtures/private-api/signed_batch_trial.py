"""Offline signed selector preparation; no nft or network privileges."""

import tempfile
from pathlib import Path

from address_selector_race import signed_batch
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


if __name__ == "__main__":
    main()
