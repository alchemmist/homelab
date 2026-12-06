"""Offline endpoint success must not become outage acceptance."""

from typing import cast

from ci.quality.public_survivors import endpoint_coverage

type ResultMap = dict[tuple[str, str, str], object]
type Coverage = dict[tuple[str, str], dict[str, object]]


def _coverage(catalog: dict[str, object], results: ResultMap) -> Coverage:
    """Re-enter the typed contract while preserving truthy non-bool results."""
    return endpoint_coverage(catalog, cast("dict[tuple[str, str, str], bool]", results))


def _g(value: object) -> dict[str, object]:
    """Narrow one decoded catalog mapping."""
    return cast("dict[str, object]", value)


def test_complete_endpoint_matrix_is_not_survivor_evidence() -> None:
    """A passing matrix is unverified unless its evidence is accepted."""
    catalog: dict[str, object] = {
        "replicas": {"home": {}, "nl": {}, "moscow": {}},
        "hosts": {"app": {"example.test": {}}},
    }
    results: ResultMap = {("app", "example.test", entry): True for entry in _g(catalog["replicas"])}
    row = _coverage(catalog, results)["app", "example.test"]
    assert row["all_fixed_ip_endpoints_pass"] is True
    assert set(_g(row["sole_survivor_evidence"]).values()) == {"unverified"}
    results.pop(("app", "example.test", "nl"))
    assert (
        _coverage(catalog, results)["app", "example.test"]["all_fixed_ip_endpoints_pass"] is False
    )
    results["app", "example.test", "nl"] = 1
    assert (
        _coverage(catalog, results)["app", "example.test"]["all_fixed_ip_endpoints_pass"] is False
    )


def test_excluded_route_remains_excluded_despite_success() -> None:
    """External DNS success never upgrades into a self-IP endpoint pass."""
    catalog: dict[str, object] = {
        "replicas": {"home": {}},
        "hosts": {"app": {"example.test": {"dns": "external"}}},
    }
    row = _coverage(catalog, {("app", "example.test", "home"): True})["app", "example.test"]
    assert row["all_fixed_ip_endpoints_pass"] is False
    assert _g(row["sole_survivor_evidence"])["home"] == "external DNS; not a self-IP case"


def test_survivor_requires_complete_unique_independent_provenance() -> None:
    """Accept only complete, unique, mutually independent evidence rows."""
    catalog: dict[str, object] = {
        "replicas": {"home": {}, "nl": {}, "moscow": {}},
        "hosts": {"app": {"example.test": {}}},
    }
    replicas = _g(catalog["replicas"])
    results = {("app", "example.test", site): True for site in replicas}
    evidence: list[dict[str, object]] = [
        {
            "namespace": "app",
            "host": "example.test",
            "site": site,
            "status": "pass",
            "endpoint_evidence": "https-log",
            "isolation_evidence": "isolation-log",
            "dns_evidence": "dns-log",
        }
        for site in replicas
    ]

    def accepted(rows: "list[dict[str, object]]") -> bool:
        """Report survivor acceptance for one candidate evidence set."""
        record = endpoint_coverage(catalog, results, rows)["app", "example.test"]
        return bool(record["sole_survivor_acceptance"])

    assert accepted(evidence)
    assert not accepted(evidence[:-1])
    assert not accepted([*evidence, evidence[0]])
    assert not accepted([{**row, "isolation_evidence": ""} for row in evidence])
    assert not accepted([{**row, "isolation_evidence": "https-log"} for row in evidence])
    assert not accepted([{**row, "host": "wrong.test"} for row in evidence])
