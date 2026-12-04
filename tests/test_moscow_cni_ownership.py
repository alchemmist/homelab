import pytest

from tools.watchdog.runtime.portmap import verify

SID = "a" * 64
DATA = """*nat
-A PREROUTING -m addrtype --dst-type LOCAL -j CNI-HOSTPORT-DNAT
-A OUTPUT -m addrtype --dst-type LOCAL -j CNI-HOSTPORT-DNAT
-A CNI-DN-aaa -d 127.0.0.1/32 -p tcp -m tcp --dport 49643 -j DNAT --to-destination 10.42.7.62:19443
-A CNI-HOSTPORT-DNAT -p tcp -m comment --comment 'dnat name: "cbr0" id: "SANDBOX"' -m multiport --dports 49643 -j CNI-DN-aaa
COMMIT""".replace("SANDBOX", SID)
OPTS = dict(public="127.0.0.1", bindings={("tcp", 49643): 19443})


def test_claim_and_release_are_distinct():
    verify([DATA, ""], SID, "10.42.7.62", **OPTS)
    verify(["*nat\nCOMMIT", ""], **OPTS)
    with pytest.raises(ValueError):
        verify(["", DATA], **OPTS)
    for tables in (
        [DATA, DATA],
        ["", ""],
        [DATA.replace(SID, "b" * 64), ""],
        [DATA.replace("-d 127.0.0.1/32", ""), ""],
        [DATA.replace("10.42.7.62:", "10.42.7.63:"), ""],
        [DATA.replace("OUTPUT", "INPUT"), ""],
    ):
        with pytest.raises(ValueError):
            verify(tables, SID, "10.42.7.62", **OPTS)
