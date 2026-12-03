"""Offline endpoint success must not become outage acceptance."""

from ci.quality.public_survivors import endpoint_coverage


def test_complete_endpoint_matrix_is_not_survivor_evidence():
    catalog = {"replicas": {"home": {}, "nl": {}, "moscow": {}},
               "hosts": {"app": {"example.test": {}}}}
    results = {("app", "example.test", entry): True for entry in catalog["replicas"]}
    row = endpoint_coverage(catalog, results)["app", "example.test"]
    assert row["all_fixed_ip_endpoints_pass"] is True
    assert set(row["sole_survivor_evidence"].values()) == {"unverified"}
    results.pop(("app", "example.test", "nl"))
    assert endpoint_coverage(catalog, results)["app", "example.test"]["all_fixed_ip_endpoints_pass"] is False
    results["app", "example.test", "nl"] = 1
    assert endpoint_coverage(catalog, results)["app", "example.test"]["all_fixed_ip_endpoints_pass"] is False


def test_excluded_route_remains_excluded_despite_success():
    catalog = {"replicas": {"home": {}},
               "hosts": {"app": {"example.test": {"dns": "external"}}}}
    row = endpoint_coverage(catalog, {("app", "example.test", "home"): True})["app", "example.test"]
    assert row["all_fixed_ip_endpoints_pass"] is False
    assert row["sole_survivor_evidence"]["home"] == "external DNS; not a self-IP case"


def test_survivor_requires_complete_unique_independent_provenance():
    catalog = {"replicas": {"home": {}, "nl": {}, "moscow": {}},
               "hosts": {"app": {"example.test": {}}}}
    results = {("app", "example.test", site): True for site in catalog["replicas"]}
    evidence = [dict(namespace="app", host="example.test", site=site, status="pass",
                     endpoint_evidence="https-log", isolation_evidence="isolation-log",
                     dns_evidence="dns-log") for site in catalog["replicas"]]
    def accepted(rows):
        return endpoint_coverage(catalog, results, rows)["app", "example.test"]["sole_survivor_acceptance"]
    assert accepted(evidence)
    assert not accepted(evidence[:-1])
    assert not accepted(evidence + [evidence[0]])
    assert not accepted([dict(row, isolation_evidence="") for row in evidence])
    assert not accepted([dict(row, isolation_evidence="https-log") for row in evidence])
    assert not accepted([dict(row, host="wrong.test") for row in evidence])
