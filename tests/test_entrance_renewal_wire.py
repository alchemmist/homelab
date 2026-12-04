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
