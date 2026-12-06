"""Ownership contracts for the Moscow CNI portmap verifier."""

import pytest

from tools.watchdog.runtime.portmap import verify

SID = "a" * 64
POD = "10.42.7.62"
PUBLIC_OPTION = "127.0.0.1"
BINDINGS_OPTION: dict[tuple[str, int], int] = {("tcp", 49643): 19443}
DATA = "\n".join(
    [
        "*nat",
        "-A PREROUTING -m addrtype --dst-type LOCAL -j CNI-HOSTPORT-DNAT",
        "-A OUTPUT -m addrtype --dst-type LOCAL -j CNI-HOSTPORT-DNAT",
        "-A CNI-DN-aaa -d 127.0.0.1/32 -p tcp -m tcp --dport 49643 -j DNAT"
        " --to-destination 10.42.7.62:19443",
        (
            "-A CNI-HOSTPORT-DNAT -p tcp -m comment --comment "
            f'\'dnat name: "cbr0" id: "{SID}"\' -m multiport --dports 49643 -j CNI-DN-aaa'
        ),
        "COMMIT",
    ]
)
REFUSALS = [
    (r"^ambiguous address or destination$", [DATA, DATA]),
    (r"^missing public bindings$", ["", ""]),
    (r"^unverified sandbox chain$", [DATA.replace(SID, "b" * 64), ""]),
    (r"^expected one -d$", [DATA.replace("-d 127.0.0.1/32", ""), ""]),
    (r"^ambiguous address or destination$", [DATA.replace("10.42.7.62:", "10.42.7.63:"), ""]),
    (r"^missing hook$", [DATA.replace("OUTPUT", "INPUT"), ""]),
]


def claim(tables: list[str], sandbox: str | None = SID, pod: str | None = POD) -> None:
    """Verify one claimed mapping pair under the reviewed fixture options."""
    verify(tables, sandbox, pod, public=PUBLIC_OPTION, bindings=BINDINGS_OPTION)


def test_claim_and_release_are_distinct() -> None:
    """A held claim verifies distinctly from its released and refused drifts."""
    claim([DATA, ""])
    claim(["*nat\nCOMMIT", ""], sandbox=None, pod=None)
    with pytest.raises(ValueError, match=r"^CNI mapping still present$"):
        claim(["", DATA], sandbox=None, pod=None)
    for pattern, tables in REFUSALS:
        with pytest.raises(ValueError, match=pattern):
            claim(tables)
