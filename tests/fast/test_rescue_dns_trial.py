"""Keep the isolated discovery trial separate from scheduled ingestion."""

import re
from unittest.mock import patch

import pytest

from scripts import rescue_dns_trial as check

POD = "metrics-shadow-v1-example-abcde"


def test_guarded_dns_only() -> None:
    """The target comes from A discovery and not a fallback or a replacement label."""
    target, config = check.trial()
    (job,) = config["scrape_configs"]
    assert "static_configs" not in job
    assert job["dns_sd_configs"] == [{"names": ["socrat-2."], "type": "A", "port": 9100}]
    (rule,) = job["relabel_configs"]
    assert rule["action"] == "keep"
    assert rule["source_labels"] == ["__address__"]
    assert re.fullmatch(rule["regex"], target)
    assert not re.fullmatch(rule["regex"], target.replace(".", "x"))
    assert not re.fullmatch(rule["regex"], "192.0.2.2:9100")


@pytest.mark.parametrize(
    "case", ["ok", "name", "answer", "instance", "dropped", "interval", "source"]
)
def test_require_parity(case: str) -> None:
    """A different host, lost identity, or label drift cannot pass."""
    target, _ = check.trial()
    labels = {
        "__address__": target,
        "instance": target,
        "job": check.JOB,
        "__param_collect[]": "other" if case == "source" else "textfile",
    }
    candidate = {
        "discoveredLabels": {
            "__meta_dns_name": "other." if case == "name" else check.NAME,
            "__address__": "other" if case == "answer" else target,
        },
        "labels": dict(labels),
    }
    if case == "instance":
        candidate["labels"]["instance"] = "socrat-2.:9100"
    if case == "interval":
        candidate["labels"]["__scrape_interval__"] = "1m"
    if case == "dropped":
        candidate["labels"] = {}
    with patch.object(check, "discover", side_effect=[{"labels": labels}, candidate]):
        if case == "ok":
            check.verify(POD)
        else:
            with pytest.raises(ValueError):
                check.verify(POD)


@pytest.mark.parametrize("response", [b"[]", b"[{},{}]"])
def test_refuse_nonunique_result(response: bytes) -> None:
    """Never accept the first row and ignore missing or additional targets."""
    with patch("scripts.rescue_dns_trial.subprocess.run") as run:
        run.return_value.stdout = response
        with pytest.raises(ValueError):
            check.discover(POD, check.trial()[1])
    assert run.call_args.args[0][-6:] == [
        "/bin/promtool",
        "check",
        "service-discovery",
        "--timeout=4s",
        "/dev/stdin",
        check.JOB,
    ]


@pytest.mark.parametrize("case", ["ok", "address", "instance", "timing"])
def test_fixed_name_label_contract(case: str) -> None:
    """Only the internal dial address changes, never the existing instance label."""
    target, config = check.fixed_name_trial()
    (job,) = config["scrape_configs"]
    assert "dns_sd_configs" not in job
    assert job["static_configs"] == [
        {"targets": ["socrat-2.:9100"], "labels": {"instance": target}}
    ]
    labels = {
        "__address__": target,
        "instance": target,
        "job": check.JOB,
        "__param_collect[]": "textfile",
    }
    dns = {
        "discoveredLabels": {"__meta_dns_name": check.NAME, "__address__": target},
        "labels": labels,
    }
    fixed = {**labels, "__address__": "socrat-2.:9100"}
    if case == "address":
        fixed["__address__"] = target
    if case == "instance":
        fixed["instance"] = "socrat-2.:9100"
    if case == "timing":
        fixed["__scrape_interval__"] = "1m"
    with patch.object(check, "discover", side_effect=[{"labels": labels}, dns, {"labels": fixed}]):
        if case == "ok":
            check.verify(POD, fixed_name=True)
        else:
            with pytest.raises(ValueError, match="Fixed-name label mismatch"):
                check.verify(POD, fixed_name=True)
