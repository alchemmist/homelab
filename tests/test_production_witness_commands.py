"""No production connections: exercise the exact command and cutoff policies."""

import pytest

from ci.quality.production_witness import command


@pytest.mark.parametrize("site", ["home", "nl", "moscow"])
def test_independent_survivor(site):
    assert command("survivor", {"SURVIVOR": site}) == [
        "bash",
        "ci/quality/runner_entrance_loss.sh",
        site,
    ]


@pytest.mark.parametrize(
    "operation,key", [("issued", "SITE"), ("survivor", "SURVIVOR")]
)
def test_unknown_site_cannot_dispatch(operation, key):
    with pytest.raises(ValueError):
        command(operation, {key: "all"})


def test_renewal_gate_preserved():
    assert command("renewal", {"REQUIRE_CHANGE": "true"})[-1] == "--require-change"
    assert "--require-change" not in command("renewal", {"REQUIRE_CHANGE": "false"})
    for env in (
        {},
        {"REQUIRE_CHANGE": "yes"},
        {"REQUIRE_CHANGE": "false", "GITHUB_EVENT_NAME": "schedule"},
    ):
        with pytest.raises(ValueError):
            command("renewal", env)


@pytest.mark.parametrize("op", ["observer", "unknown"])
def test_inline_and_unknown_operations_are_not_subprocesses(op):
    with pytest.raises(ValueError, match="Not a subprocess witness"):
        command(op, {})
