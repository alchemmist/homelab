import pytest

from ci.quality.entrance_renewal_wire import evaluate


@pytest.mark.parametrize(
    "row,other,expected",
    [
        (["old", "old"], "old", "baseline"),
        (["next", "next"], "next", "changed"),
        (["next", None], "next", "unobserved"),
        (["old", "next"], "next", "different-across-sites"),
        (["next", "next"], "other", "split-certificate-group"),
    ],
)
def test_cohort(row, other, expected):
    base = {h: {"uid": "same", "leaf": "old"} for h in "ab"}
    observed = {"a": dict(zip("xy", row)), "b": dict.fromkeys("xy", other)}
    assert evaluate(base, "xy", observed)["a"] == expected


def test_missing_site_is_not_success():
    with pytest.raises(ValueError):
        evaluate({"a": {"uid": "1", "leaf": "old"}}, "xy", {"a": {"x": "next"}})


@pytest.mark.parametrize(
    "fault", [None, "wrong-leaf", "missing-site", "missing-name", "extra-site"]
)
def test_exact_issued_leaf_on_every_site(fault):
    from ci.quality.entrance_revision_inventory import wire_matches

    issued = {"a": {"leaf": "a" * 64}}
    row = dict.fromkeys(("home", "nl", "moscow"), "a" * 64)
    observed = {"a": row}
    if fault == "wrong-leaf":
        row.update(dict.fromkeys(row, "b" * 64))
    elif fault == "missing-site":
        del row["nl"]
    elif fault == "missing-name":
        observed.clear()
    elif fault == "extra-site":
        row["other"] = "a" * 64
    assert wire_matches(issued, {"publicLeaves": observed}) is (fault is None)


def test_syncthing_addition_requires_existing_baseline_and_exact_new_leaf():
    from ci.quality.syncthing_renewal_baseline import HOST, additive

    previous = {"old": {"uid": "old", "revision": 1, "leaf": "a" * 64}}
    issued = {**previous, HOST: {"uid": "new", "revision": 1, "leaf": "b" * 64}}
    wire = {
        "publicLeaves": {
            h: dict.fromkeys(("home", "nl", "moscow"), row["leaf"])
            for h, row in issued.items()
        }
    }
    assert additive(previous, issued, wire) == issued
    with pytest.raises(ValueError):
        additive(previous, {**issued, "old": {**issued["old"], "revision": 2}}, wire)
    with pytest.raises(ValueError):
        additive(previous, {**issued, HOST: {**issued[HOST], "uid": "old"}}, wire)
    wire["publicLeaves"][HOST].pop("nl")
    with pytest.raises(ValueError):
        additive(previous, issued, wire)
