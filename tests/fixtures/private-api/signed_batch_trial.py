"""Offline signed selector preparation; no nft or network privileges."""

from pathlib import Path
from tempfile import TemporaryDirectory

from address_selector_race import ENDS, signed_batch, start_bound_round
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from kernel_expiry import PORT

from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_round import WitnessRound
from tools.private_api_dns.witness_statement import statement

SELECTOR_PORT = 12345
ZERO_TOKEN = "0" * 16
ONE_TOKEN = "1" * 16
ARMED_SETS_PER_SCRIPT = 2


def main() -> None:
    """Run the offline signed selector preparation trial."""
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: key.public_key().public_bytes_raw() for w, key in keys.items()}
    with TemporaryDirectory() as work:
        root = Path(work)

        def prepare(
            gen: int, site: str, staged: str, epoch: int, now: float, voters: "tuple[str, ...]"
        ) -> str:
            """Prepare one signed batch for the reviewed generation tuple."""
            round_ = WitnessRound(gen, pins, lambda: 10.0)
            ready = {s: s == site for s in SITES}
            for w in voters:
                sig = keys[w].sign(statement(w, gen, round_.nonce, ready))
                round_.record(w, ready, sig)

            def query(_: int, kind: str) -> "tuple[str, ...]":
                return (f'"{gen}"',) if kind == "TXT" else (SITES[staged],)

            return signed_batch(
                round_, SELECTOR_PORT, query, root, epoch, ZERO_TOKEN, ONE_TOKEN, lambda: now
            )

        both = ("home", "moscow")
        for args, error in [
            ((83, "home", "home", 1, 10.0, both[:1]), "NO_STAGED_QUORUM"),
            ((83, "home", "moscow", 1, 10.0, both), "NO_STAGED_QUORUM"),
            ((83, "home", "home", 1, 70.0, both), "EXPIRED_AFTER_RESERVATION"),
        ]:
            try:
                prepare(*args)
            except ValueError as exc:
                assert str(exc) == error
            else:
                raise AssertionError(error)
        assert (root / "mark-00000001").exists()
        for gen, site in [(83, "home"), (84, "moscow")]:
            batch = prepare(gen=gen, site=site, staged=site, epoch=gen, now=11.0, voters=both)
            routes = [line for line in batch.splitlines() if " dnat ip to " in line]
            protocols = ("udp", "tcp")
            assert len(routes) == len(protocols)
            for proto in protocols:
                expected = f"{proto} dport {PORT} ct mark set {gen} dnat ip to {ENDS[site]}:{PORT}"
                assert sum(line.endswith(expected) for line in routes) == 1

        for epoch, late in [(85, False), (86, True)]:
            verify_prearmed_round(root, pins, keys, epoch, late=late)


def verify_prearmed_round(
    root: Path,
    pins: dict[str, bytes],
    keys: dict[str, Ed25519PrivateKey],
    epoch: int,
    *,
    late: bool,
) -> None:
    """Give each bound finish its own clock, captured script and generation."""
    previous = "2" * 16
    armed: list[str] = []
    now = [100.0]

    def apply(script: str) -> None:
        """Collect the armed nft script and advance the synthetic clock."""
        armed.append(script)
        now[0] += 5

    nonce, record, finish = start_bound_round(
        previous, root, epoch, epoch, pins, lambda: now[0], apply
    )
    target = armed[0].split(" w_", 1)[1][:16]
    assert armed[0].count("create set ") == ARMED_SETS_PER_SCRIPT
    ready = {s: s == "moscow" for s in SITES}
    for w in ("home", "moscow"):
        record(w, ready, keys[w].sign(statement(w, epoch, nonce, ready)))
    now[0] = 160.0 if late else 159.0

    def readback(_: int, kind: str) -> "tuple[str, ...]":
        return (f'"{epoch}"',) if kind == "TXT" else (SITES["moscow"],)

    try:
        batch = finish(12345, readback)
    except ValueError as exc:
        assert late is True
        assert str(exc) == "PREARM_WINDOW_EXPIRED"
    else:
        assert late is False
        assert f"owner_{previous}" in batch
        assert f"@w_{target}" in batch
        assert f"@a_{target}" in batch
    assert (root / f"mark-{epoch:08x}").exists()


if __name__ == "__main__":
    main()
