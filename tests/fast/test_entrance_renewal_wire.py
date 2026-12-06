"""Entrance renewal wire verdicts for the trusted TLS leaf observers."""

import pytest

from ci.quality.entrance_renewal_wire import evaluate


@pytest.mark.parametrize(
    ("row", "other", "expected"),
    [
        (["old", "old"], "old", "baseline"),
        (["next", "next"], "next", "changed"),
        (["next", None], "next", "unobserved"),
        (["old", "next"], "next", "different-across-sites"),
        (["next", "next"], "other", "split-certificate-group"),
    ],
)
def test_cohort(row: list[str | None], other: str | None, expected: str) -> None:
    base: dict[str, dict[str, str]] = {h: {"uid": "same", "leaf": "old"} for h in "ab"}
    observed = {"a": dict(zip("xy", row, strict=True)), "b": dict.fromkeys("xy", other)}
    assert evaluate(base, "xy", observed)["a"] == expected


def test_missing_site_is_not_success() -> None:
    with pytest.raises(ValueError, match="missing site observation"):
        evaluate({"a": {"uid": "1", "leaf": "old"}}, "xy", {"a": {"x": "next"}})


@pytest.mark.parametrize(
    "fault", [None, "wrong-leaf", "missing-site", "missing-name", "extra-site"]
)
def test_exact_issued_leaf_on_every_site(fault: str | None) -> None:
    from ci.quality.entrance_revision_inventory import wire_matches

    issued: dict[str, dict[str, object]] = {"a": {"leaf": "a" * 64}}
    row: dict[str, str] = dict.fromkeys(("home", "nl", "moscow"), "a" * 64)
    observed: dict[str, dict[str, str]] = {"a": row}
    if fault == "wrong-leaf":
        row.update(dict.fromkeys(row, "b" * 64))
    elif fault == "missing-site":
        del row["nl"]
    elif fault == "missing-name":
        observed.clear()
    elif fault == "extra-site":
        row["other"] = "a" * 64
    assert wire_matches(issued, {"publicLeaves": observed}) is (fault is None)


def test_syncthing_addition_requires_existing_baseline_and_exact_new_leaf() -> None:
    from ci.quality.syncthing_browser_wire import HOST
    from ci.quality.syncthing_renewal_baseline import additive

    previous: dict[str, dict[str, object]] = {
        "old": {"uid": "old", "revision": 1, "leaf": "a" * 64}
    }
    issued = {**previous, HOST: {"uid": "new", "revision": 1, "leaf": "b" * 64}}
    public_leaves: dict[str, dict[str, object]] = {
        h: dict.fromkeys(("home", "nl", "moscow"), row["leaf"]) for h, row in issued.items()
    }
    wire = {"publicLeaves": public_leaves}
    assert additive(previous, issued, wire) == issued
    with pytest.raises(ValueError, match="existing issuance changed"):
        additive(previous, {**issued, "old": {**issued["old"], "revision": 2}}, wire)
    with pytest.raises(ValueError, match="dedicated first issuance"):
        additive(previous, {**issued, HOST: {**issued[HOST], "uid": "old"}}, wire)
    public_leaves[HOST].pop("nl")
    with pytest.raises(ValueError, match="incomplete or different"):
        additive(previous, issued, wire)
