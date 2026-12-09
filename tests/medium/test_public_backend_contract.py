"""Port-, owner- and protocol-specific backend selection before web staging."""

import copy
import subprocess
from collections.abc import Callable
from ipaddress import IPv4Network
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_backend import servers
from ci.quality.public_backend_contract import PREFIX, inventory
from ci.quality.public_path_diff import path_diff
from ci.quality.public_path_rule import (
    path_rule,
    source_priority,
    unchanged_host_matchers,
    unchanged_path_matcher,
)

DECLARED_SOURCE_PRIORITY = 155
TIE_ROUTE_COUNT = 2
HOST_MATCHER_COUNT = 2

type Mutation = Callable[
    [dict[str, object], dict[str, object], dict[str, object], dict[str, object]], None
]


def _child(holder: dict[str, object], key: str) -> dict[str, object]:
    return cast("dict[str, object]", holder[key])


def _kids(holder: dict[str, object], key: str) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", holder[key])


def _spec(holder: dict[str, object]) -> dict[str, object]:
    return _child(holder, "spec")


def _errors(report: dict[str, object]) -> list[str]:
    return cast("list[str]", report["errors"])


def _endpoint(slice_: dict[str, object]) -> dict[str, object]:
    endpoints = cast("list[object]", slice_["endpoints"])
    return cast("dict[str, object]", endpoints[0])


def item(kind: str, name: str, **fields: object) -> dict[str, object]:
    return {"kind": kind, "metadata": {"namespace": "app", "name": name}, **fields}


def fixture() -> tuple[dict[str, object], list[dict[str, object]]]:
    catalog: dict[str, object] = {
        "hosts": {"app": {"site.test": {}, "vpn.test": {"route": "vpn-transit"}}}
    }
    service = item(
        "Service",
        "backend",
        spec={
            "clusterIP": "10.43.0.10",
            "ports": [{"name": "secure", "port": 443, "targetPort": 8443}],
        },
    )
    service_meta = _child(service, "metadata")
    service_meta["annotations"] = {
        PREFIX + "service.serverstransport": "app-verified@kubernetescrd"
    }
    slices = item(
        "EndpointSlice",
        "backend-x",
        ports=[{"name": "secure", "port": 8443}],
        endpoints=[{"addresses": ["10.42.1.10"], "conditions": {"ready": True}}],
    )
    _child(slices, "metadata")["labels"] = {"kubernetes.io/service-name": "backend"}
    ing = item(
        "Ingress",
        "route",
        spec={
            "ingressClassName": "traefik",
            "rules": [
                {
                    "host": "site.test",
                    "http": {
                        "paths": [
                            {
                                "path": "/",
                                "pathType": "Prefix",
                                "backend": {
                                    "service": {
                                        "name": "backend",
                                        "port": {"name": "secure"},
                                    }
                                },
                            }
                        ]
                    },
                }
            ],
        },
    )
    ing_meta = _child(ing, "metadata")
    ing_meta["annotations"] = {
        PREFIX + "router.middlewares": "app-guard@kubernetescrd",
        PREFIX + "router.priority": "150",
    }
    return catalog, [
        ing,
        service,
        slices,
        item(
            "Middleware",
            "guard",
            spec={
                "forwardAuth": {
                    "address": "https://site.test/auth",
                    "trustForwardHeader": False,
                }
            },
        ),
        item(
            "ServersTransport",
            "verified",
            spec={"serverName": "site.test", "insecureSkipVerify": False},
        ),
    ]


def test_preserves_upstream_and_auth_references() -> None:
    catalog, objects = fixture()
    report = inventory(catalog, objects)
    assert not report["errors"]
    rows = _kids(report, "routes")
    assert len(rows) == 1
    row = rows[0]
    assert (row["service"], row["port"], row["scheme"], row["transport"]) == (
        "app/backend",
        443,
        "https",
        "app-verified@kubernetescrd",
    )
    assert row["middlewares"] == ["app-guard@kubernetescrd"]
    assert row["priority"] == "150"
    _child(_child(objects[1], "metadata"), "annotations")[PREFIX + "service.serversscheme"] = "h2c"
    assert _kids(inventory(catalog, objects), "routes")[0]["scheme"] == "h2c"


@pytest.mark.parametrize(
    "fault",
    [
        "auth",
        "transport",
        "skip-verify",
        "port",
        "not-ready",
        "terminating",
        "external",
        "class",
        "empty-paths",
    ],
)
def test_missing_dependencies_fail_the_gate(fault: str) -> None:
    catalog, objects = fixture()
    ing, svc, sl, guard, transport = objects
    if fault == "auth":
        objects.remove(guard)
    elif fault == "transport":
        objects.remove(transport)
    elif fault == "skip-verify":
        _spec(transport)["insecureSkipVerify"] = True
    elif fault == "port":
        _kids(sl, "ports")[0]["name"] = "other"
    elif fault == "not-ready":
        _child(_endpoint(sl), "conditions")["ready"] = False
    elif fault == "terminating":
        _child(_endpoint(sl), "conditions")["terminating"] = True
    elif fault == "external":
        _spec(svc)["type"] = "ExternalName"
    elif fault == "class":
        _spec(ing)["ingressClassName"] = "private"
    else:
        http = _child(_kids(_spec(ing), "rules")[0], "http")
        http["paths"] = []
    assert inventory(catalog, objects)["errors"]


def test_closed_path_rules_do_not_widen_segment_or_exact_matches() -> None:
    host = "site.test"
    assert (
        path_rule(host, "/public/", "Prefix")
        == path_rule(host, "/public", "Prefix")
        == "Host(`site.test`) && (Path(`/public`) || PathPrefix(`/public/`))"
    )
    assert (
        path_rule(host, "/change-password/", "Exact")
        == "Host(`site.test`) && Path(`/change-password/`)"
    )
    assert path_rule(host, "/", "Prefix") == "Host(`site.test`) && PathPrefix(`/`)"
    cases = [
        ("*.test", "/", "Prefix"),
        ("site.test", "/public//x", "Prefix"),
        ("site.test", "/public/../x", "Prefix"),
        ("site.test", "/x?query", "Exact"),
        ("site.test", "/x`", "Exact"),
        ("site.test", "/x", "ImplementationSpecific"),
    ]
    for name, path, kind in cases:
        with pytest.raises(ValueError, match="unsupported public"):
            path_rule(name, path, kind)


def test_implicit_priority_is_from_source_not_rewritten_matcher_length() -> None:
    host = "site.invalid"
    path = "/public/"
    old = len('Host("site.invalid") && PathPrefix("/public/")')
    assert source_priority(host, path, "Prefix", strict_prefix=False) == old
    assert old < old + 1 < len(path_rule(host, path, "Prefix"))
    assert source_priority(host, path, "Prefix", strict_prefix=True) == len(
        path_rule(host, path, "Prefix")
    )
    assert (
        source_priority(
            host, path, "Prefix", strict_prefix=False, declared=DECLARED_SOURCE_PRIORITY
        )
        == DECLARED_SOURCE_PRIORITY
    )
    assert source_priority(host, "/", "Prefix", strict_prefix=False) == source_priority(
        host, "/", "Prefix", strict_prefix=True
    )
    with pytest.raises(ValueError, match="unconfirmed original priority"):
        source_priority(host, path, "Prefix", strict_prefix=None)


def test_path_diff_reports_winning_auth_owner_and_ties_not_just_http_service() -> None:
    rows: list[dict[str, object]] = [
        {
            "host": "site.test",
            "path": "/",
            "pathType": "Prefix",
            "owner": "site/ui",
            "service": "site/app",
            "priority": None,
        },
        {
            "host": "site.test",
            "path": "/webhook",
            "pathType": "Prefix",
            "owner": "site/machine",
            "service": "site/app",
            "priority": "200",
        },
    ]
    report = path_diff(rows, source_strict=False)
    assert len(report) == 1
    one = report[0]
    assert one["witness"] == "/webhook-probe"
    assert one["original"] == [rows[1]]
    assert one["candidate"] == [rows[0]]
    assert not path_diff(rows, source_strict=True)
    rows.append({**rows[1], "owner": "site/other"})
    strict = path_diff(rows, source_strict=True)
    assert any(len(_kids(finding, "candidate")) == TIE_ROUTE_COUNT for finding in strict)


@pytest.mark.parametrize("path", ["/public/", "/api/v1"])
@pytest.mark.parametrize("priority", [0, 160])
def test_closed_compiler_refuses_non_equivalent_prefix_even_with_priority(
    path: str, priority: int
) -> None:
    with pytest.raises(ValueError, match="scope review"):
        unchanged_path_matcher("site.test", path, "Prefix", source_strict=False, declared=priority)
    strict = unchanged_path_matcher(
        "site.test", path, "Prefix", source_strict=True, declared=priority
    )
    assert strict[1] == (priority or len(strict[0]))
    assert unchanged_path_matcher(
        "site.test", path, "Exact", source_strict=False
    ) == unchanged_path_matcher("site.test", path, "Exact", source_strict=True)
    assert unchanged_path_matcher(
        "site.test", "/", "Prefix", source_strict=False
    ) == unchanged_path_matcher("site.test", "/", "Prefix", source_strict=True)


def test_host_compilation_does_not_return_fallback_without_blocked_specific_route() -> None:
    paths = [("/", "Prefix", 10), ("/public/", "Prefix", DECLARED_SOURCE_PRIORITY)]
    with pytest.raises(ValueError, match="scope review"):
        unchanged_host_matchers("site.test", paths, source_strict=False)
    matchers = unchanged_host_matchers("site.test", paths, source_strict=True)
    assert len(matchers) == HOST_MATCHER_COUNT


def test_same_ref_body_changes_are_visible_without_dumping_contents() -> None:
    catalog, objects = fixture()
    before = inventory(catalog, objects)
    assert not before["errors"]
    forward_auth = _child(_spec(objects[3]), "forwardAuth")
    forward_auth["address"] = "https://site.test/other-auth"
    _spec(objects[4])["serverName"] = "other.test"
    after = inventory(catalog, objects)
    assert not after["errors"]
    old, new = _kids(before, "routes")[0], _kids(after, "routes")[0]
    assert old["middlewareBodies"] != new["middlewareBodies"]
    assert old["transportDigest"] != new["transportDigest"]
    assert old["middlewares"] == new["middlewares"]
    assert old["transport"] == new["transport"]
    assert "other-auth" not in str(after)
    assert "other.test" not in str(after)


@pytest.mark.parametrize("change", ["trust", "chain", "transport-option", "middleware-option"])
def test_unrehearsed_crd_shapes_block_route_comparison(change: str) -> None:
    catalog, objects = fixture()
    forward_auth = _child(_spec(objects[3]), "forwardAuth")
    if change == "trust":
        forward_auth["trustForwardHeader"] = True
    elif change == "chain":
        rewrite_spec = objects[3]
        rewrite_spec["spec"] = {"chain": {"middlewares": [{"name": "unknown"}]}}
    elif change == "middleware-option":
        forward_auth["authResponseHeaders"] = ["X-Fixture"]
    else:
        _spec(objects[4])["rootCAsSecrets"] = ["some-ca"]
    assert inventory(catalog, objects)["errors"]


def test_unnamed_service_port_must_match_numeric_target_not_frontend() -> None:
    catalog, objects = fixture()
    rules = _kids(_spec(objects[0]), "rules")
    paths = _kids(_child(rules[0], "http"), "paths")
    backend = _child(paths[0], "backend")
    _child(backend, "service")["port"] = {"number": 443}
    ports = _kids(_spec(objects[1]), "ports")
    del ports[0]["name"]
    del _kids(objects[2], "ports")[0]["name"]
    assert not inventory(catalog, objects)["errors"]
    _kids(objects[2], "ports")[0]["port"] = 443
    assert inventory(catalog, objects)["errors"]
    del ports[0]["targetPort"]
    assert not inventory(catalog, objects)["errors"]


def test_malformed_path_does_not_become_catchall() -> None:
    with pytest.raises(ValueError, match="unsupported public path"):
        path_rule("site.test", None, "Prefix")


def test_malformed_service_port_is_not_a_ready_target() -> None:
    catalog, objects = fixture()
    del _kids(_spec(objects[1]), "ports")[0]["port"]
    report = inventory(catalog, objects)
    assert not _kids(report, "routes")
    assert any("malformed Service port" in e for e in _errors(report))


def test_named_target_uses_slice_resolution_not_frontend_port() -> None:
    """Assert the Service port — not its targetPort — names the backend port."""
    catalog, objects = fixture()
    _kids(_spec(objects[1]), "ports")[0]["targetPort"] = "tls-listener"
    assert not inventory(catalog, objects)["errors"]
    _kids(objects[2], "ports")[0]["name"] = "tls-listener"
    assert inventory(catalog, objects)["errors"]


def test_malformed_duplicate_port_cannot_disappear_during_name_lookup() -> None:
    catalog, objects = fixture()
    _kids(_spec(objects[1]), "ports").append({"name": "secure", "port": "443"})
    report = inventory(catalog, objects)
    assert not _kids(report, "routes")
    assert any("malformed Service port" in e for e in _errors(report))


SCHOOLBOT_NS = "schoolbot"
SCHOOLBOT_HTTP_PORT = 80
SCHOOLBOT_POD_ADDR = "10.42.8.9"
SCHOOLBOT_TARGET_PORT = 8000
POD_NETWORK = IPv4Network("10.42.0.0/16")
SCHOOLBOT_EXPECTED = (SCHOOLBOT_NS, "schoolbot", SCHOOLBOT_HTTP_PORT)
SCHOOLBOT_REJECT_MATCH = r"(unverified|unexpected|unsupported|endpoint)"


def _servers(
    service: dict[str, object],
    slice_: dict[str, object],
    pod_: dict[str, object],
) -> list[dict[str, object]]:
    return servers(
        service,
        [slice_],
        [pod_],
        expected=SCHOOLBOT_EXPECTED,
        pod_network=POD_NETWORK,
    )


def _schoolbot_fixtures() -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    """Render the schoolbot chart and synthesize matching Pod/slice fixtures."""
    from ci.quality.public_web import ROOT

    args = [
        "helm",
        "template",
        "schoolbot",
        str(ROOT / "charts/schoolbot"),
        "-n",
        SCHOOLBOT_NS,
        "-f",
        str(ROOT / "deploy/schoolbot/values.yaml"),
    ]
    docs = list(yaml.safe_load_all(subprocess.check_output(args, text=True)))
    (svc,) = [d for d in docs if d and d["kind"] == "Service"]
    svc["metadata"].update(namespace=SCHOOLBOT_NS, uid="fixture-service")
    selector = svc["spec"]["selector"]
    pod: dict[str, object] = {
        "kind": "Pod",
        "metadata": {
            "uid": "fixture-pod",
            "name": "fixture",
            "namespace": SCHOOLBOT_NS,
            "labels": selector.copy(),
        },
        "spec": {},
        "status": {
            "phase": "Running",
            "podIP": SCHOOLBOT_POD_ADDR,
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }
    sl: dict[str, object] = {
        "kind": "EndpointSlice",
        "addressType": "IPv4",
        "metadata": {
            "namespace": SCHOOLBOT_NS,
            "labels": {
                "kubernetes.io/service-name": "schoolbot",
                "endpointslice.kubernetes.io/managed-by": "endpointslice-controller.k8s.io",
            },
            "ownerReferences": [
                {
                    "controller": True,
                    "uid": "fixture-service",
                    "name": "schoolbot",
                    "kind": "Service",
                    "apiVersion": "v1",
                }
            ],
        },
        "ports": [{"name": "http", "port": SCHOOLBOT_TARGET_PORT}],
        "endpoints": [
            {
                "addresses": [SCHOOLBOT_POD_ADDR],
                "conditions": {"ready": True},
                "targetRef": {
                    "kind": "Pod",
                    "namespace": SCHOOLBOT_NS,
                    "name": "fixture",
                    "uid": "fixture-pod",
                },
            }
        ],
    }
    svc["spec"]["clusterIP"] = "10.43.1.2"
    return svc, sl, pod


def _rename_reference(
    _service: dict[str, object],
    _unused: dict[str, object],
    endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    _child(endpoint, "targetRef")["uid"] = "other"


def _mismatch_address(
    _service: dict[str, object],
    _unused: dict[str, object],
    endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    endpoint["addresses"] = ["10.42.8.10"]


def _serve_frontend_port(
    _service: dict[str, object],
    slice_: dict[str, object],
    _endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    _kids(slice_, "ports")[0]["port"] = SCHOOLBOT_HTTP_PORT


def _succeeded_phase(
    _service: dict[str, object],
    _unused: dict[str, object],
    _endpoint: dict[str, object],
    pod_: dict[str, object],
) -> None:
    _child(pod_, "status")["phase"] = "Succeeded"


def _no_ready_conditions(
    _service: dict[str, object],
    _unused: dict[str, object],
    _endpoint: dict[str, object],
    pod_: dict[str, object],
) -> None:
    _child(pod_, "status")["conditions"] = []


def _rename_slice_service(
    _service: dict[str, object],
    slice_: dict[str, object],
    _endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    _child(_child(slice_, "metadata"), "labels")["kubernetes.io/service-name"] = "other"


def _stale_owner(
    _service: dict[str, object],
    slice_: dict[str, object],
    _endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    references = cast("list[dict[str, object]]", _child(slice_, "metadata")["ownerReferences"])
    references[0]["uid"] = "previous"


def _enable_host_network(
    _service: dict[str, object],
    _unused: dict[str, object],
    _endpoint: dict[str, object],
    pod_: dict[str, object],
) -> None:
    _child(pod_, "spec")["hostNetwork"] = True


def _mark_terminating(
    _service: dict[str, object],
    _unused: dict[str, object],
    endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    _child(endpoint, "conditions")["terminating"] = True


def _drop_selector_labels(
    _service: dict[str, object],
    _unused: dict[str, object],
    _endpoint: dict[str, object],
    pod_: dict[str, object],
) -> None:
    _child(pod_, "metadata")["labels"] = {}


def _annotate_https_transport(
    service: dict[str, object],
    _unused: dict[str, object],
    _endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    _child(service, "metadata")["annotations"] = {
        "traefik.ingress.kubernetes.io/service.serversscheme": "https"
    }


def _hand_managed_slice(
    _service: dict[str, object],
    slice_: dict[str, object],
    _endpoint: dict[str, object],
    _pod: dict[str, object],
) -> None:
    labels = _child(_child(slice_, "metadata"), "labels")
    labels["endpointslice.kubernetes.io/managed-by"] = "manual"


SCHOOLBOT_REJECTIONS: dict[str, Mutation] = {
    "ref": _rename_reference,
    "address": _mismatch_address,
    "port": _serve_frontend_port,
    "phase": _succeeded_phase,
    "unready": _no_ready_conditions,
    "wrong-service": _rename_slice_service,
    "wrong-owner": _stale_owner,
    "hostnet": _enable_host_network,
    "terminating": _mark_terminating,
    "selector": _drop_selector_labels,
    "transport": _annotate_https_transport,
    "manager": _hand_managed_slice,
}


def test_closed_backend_uses_schoolbot_owner_service_and_verified_pod_destinations() -> None:
    svc, slice_, pod = _schoolbot_fixtures()
    assert _servers(svc, slice_, pod) == [
        {"url": f"http://{SCHOOLBOT_POD_ADDR}:{SCHOOLBOT_TARGET_PORT}"}
    ]
    missing_ip = copy.deepcopy(pod)
    missing_status = _child(missing_ip, "status")
    assert "podIP" in missing_status
    del missing_status["podIP"]
    with pytest.raises(ValueError, match="missing observed Pod IP"):
        _servers(svc, slice_, missing_ip)
    with pytest.raises(ValueError, match="duplicate Pod UID"):
        servers(
            svc,
            [slice_],
            [pod, pod],
            expected=SCHOOLBOT_EXPECTED,
            pod_network=POD_NETWORK,
        )
    for mutate in SCHOOLBOT_REJECTIONS.values():
        service = copy.deepcopy(svc)
        candidate_slice = copy.deepcopy(slice_)
        candidate_pod = copy.deepcopy(pod)
        mutate(service, candidate_slice, _endpoint(candidate_slice), candidate_pod)
        with pytest.raises(ValueError, match=SCHOOLBOT_REJECT_MATCH):
            _servers(service, candidate_slice, candidate_pod)


def test_router_logging_and_tracing_suppression_is_not_confused_with_inheritance() -> None:
    catalog, items = fixture()
    ann = _child(_child(items[0], "metadata"), "annotations")
    prefix = PREFIX + "router.observability."

    def report() -> dict[str, object]:
        return inventory(catalog, items)

    assert _kids(report(), "routes")[0]["observability"] == {}
    ann.update(
        {
            prefix + "accesslogs": "false",
            prefix + "tracing": "false",
            prefix + "metrics": "true",
        }
    )
    result = report()
    assert not result["errors"]
    assert _kids(result, "routes")[0]["observability"] == {
        "accessLogs": False,
        "tracing": False,
        "metrics": True,
    }
    outliers = [
        (prefix + "AccessLogs", "true"),
        (prefix + "unknown", "false"),
        (prefix + "tracing", "no"),
        (prefix + "metrics", False),
        (prefix[:-1], "false"),
    ]
    for key, value in outliers:
        before = dict(ann)
        ann[key] = value
        assert any("unsupported router observability" in e for e in _errors(report()))
        ann.clear()
        ann.update(before)


def test_path_diff_preserves_source_priority_for_overlapping_exact_route() -> None:
    """Expanding Prefix syntax must not outrank an overlapping Exact router.

    The candidate's longer segment-aware expression would invert
    precedence if its length were accidentally used instead of the
    original priority, and an explicit tie must remain visible even
    when both policies agree.
    """
    prefix: dict[str, object] = {
        "host": "site.test",
        "path": "/api",
        "pathType": "Prefix",
        "owner": "site/api",
        "service": "site/api",
        "priority": None,
    }
    exact: dict[str, object] = {
        **prefix,
        "path": "/api/probe/x",
        "pathType": "Exact",
        "owner": "site/login",
        "service": "site/login",
    }
    old_prefix = source_priority("site.test", "/api", "Prefix", strict_prefix=False)
    new_prefix = source_priority("site.test", "/api", "Prefix", strict_prefix=True)
    exact_priority = source_priority("site.test", "/api/probe/x", "Exact", strict_prefix=False)
    assert old_prefix < exact_priority < new_prefix
    report = path_diff([prefix, exact], source_strict=False)
    assert all(row["witness"] != "/api/probe/x" for row in report)
    assert any(row["witness"] == "/api-probe" for row in report)
    exact["priority"] = str(old_prefix)
    tied = path_diff([prefix, exact], source_strict=False)
    tie = next(row for row in tied if row["witness"] == "/api/probe/x")
    assert len(_kids(tie, "original")) == TIE_ROUTE_COUNT
    assert len(_kids(tie, "candidate")) == TIE_ROUTE_COUNT


@pytest.mark.parametrize(
    ("serving", "accepted"),
    [(False, False), (True, True), (None, False)],
)
def test_explicit_serving_condition_must_agree_with_readiness(
    serving: object, accepted: object
) -> None:
    catalog, objects = fixture()
    _child(_endpoint(objects[2]), "conditions")["serving"] = serving
    report = inventory(catalog, objects)
    assert _kids(report, "routes")[0]["readyEndpoint"] is accepted
    assert bool(report["errors"]) is not accepted
