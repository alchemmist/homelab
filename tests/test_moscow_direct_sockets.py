from pathlib import Path
import runpy
import pytest

m = runpy.run_path(
    str(
        Path(__file__).resolve().parents[1] / "tools/watchdog/runtime/direct_sockets.py"
    )
)


@pytest.mark.parametrize(
    "bad",
    [None, "missing", "other", "wildcard", "v6", "extra", "duplicate", "wrong-scope"],
)
def test_ownership(bad):
    rows = [(*k, i) for i, k in enumerate(sorted(m["expected"]("mesh")), 1)]
    owned = {r[-1] for r in rows}
    if bad == "missing":
        rows.pop()
    if bad == "other":
        owned.remove(rows[-1][-1])
    if bad in ("wildcard", "v6"):
        rows.append(("udp", "::" if bad == "v6" else "0.0.0.0", 49586, 99))
    if bad == "extra":
        rows.append(("tcp", "0.0.0.0", 19090, 100))
        owned.add(100)
    if bad == "duplicate":
        rows.append(rows[-1])
    if bad:
        with pytest.raises(ValueError):
            m["verify"]("public" if bad == "wrong-scope" else "mesh", rows, owned)
    else:
        m["verify"]("mesh", rows, owned)
