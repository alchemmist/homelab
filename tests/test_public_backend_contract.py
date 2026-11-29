"""Test port-, owner- and protocol-specific backend selection before web staging."""

import pytest

from ci.quality.public_backend_contract import PREFIX, inventory


def item(kind: str, name: str, **fields: dict) -> dict:
    return {"kind": kind, "metadata": {"namespace": "app", "name": name}, **fields}


def fixture() -> tuple[dict, list[dict]]:
    catalog = {"hosts": {"app": {"site.test": {}, "vpn.test": {"route": "vpn-transit"}}}}
    service = item(
        "Service",
        "backend",
        spec={
            "clusterIP": "10.43.0.10",
            "ports": [{"name": "secure", "port": 443, "targetPort": 8443}],
        },
    )
    service["metadata"]["annotations"] = {
        PREFIX + "service.serverstransport": "app-verified@kubernetescrd"
    }
    slices = item(
        "EndpointSlice",
        "backend-x",
        ports=[{"name": "secure", "port": 8443}],
        endpoints=[{"addresses": ["10.42.1.10"], "conditions": {"ready": True}}],
    )
    slices["metadata"]["labels"] = {"kubernetes.io/service-name": "backend"}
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
    ing["metadata"]["annotations"] = {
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
    (row,) = report["routes"]
    assert (row["service"], row["port"], row["scheme"], row["transport"]) == (
        "app/backend",
        443,
        "https",
        "app-verified@kubernetescrd",
    )
    assert row["middlewares"] == ["app-guard@kubernetescrd"] and row["priority"] == "150"
    objects[1]["metadata"]["annotations"] = {PREFIX + "service.serversscheme": "h2c"}
    assert inventory(catalog, objects)["routes"][0]["scheme"] == "h2c"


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
        transport["spec"]["insecureSkipVerify"] = True
    elif fault == "port":
        sl["ports"][0]["name"] = "other"
    elif fault == "not-ready":
        sl["endpoints"][0]["conditions"]["ready"] = False
    elif fault == "terminating":
        sl["endpoints"][0]["conditions"]["terminating"] = True
    elif fault == "external":
        svc["spec"]["type"] = "ExternalName"
    elif fault == "class":
        ing["spec"]["ingressClassName"] = "private"
    else:
        ing["spec"]["rules"][0]["http"]["paths"] = []
    assert inventory(catalog, objects)["errors"]


def test_closed_path_rules_do_not_widen_segment_or_exact_matches() -> None:
    from ci.quality.public_path_rule import path_rule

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
    for name, path, kind in [
        ("*.test", "/", "Prefix"),
        ("site.test", "/public//x", "Prefix"),
        ("site.test", "/public/../x", "Prefix"),
        ("site.test", "/x?query", "Exact"),
        ("site.test", "/x`", "Exact"),
        ("site.test", "/x", "ImplementationSpecific"),
    ]:
        with pytest.raises(ValueError):
            path_rule(name, path, kind)


def test_implicit_priority_is_from_source_not_rewritten_matcher_length() -> None:
    from ci.quality.public_path_rule import path_rule, source_priority

    host = "site.invalid"
    path = "/public/"
    old = len('Host("site.invalid") && PathPrefix("/public/")')
    assert source_priority(host, path, "Prefix", strict_prefix=False) == old
    assert old < old + 1 < len(path_rule(host, path, "Prefix"))
    assert source_priority(host, path, "Prefix", strict_prefix=True) == len(
        path_rule(host, path, "Prefix")
    )
    assert source_priority(host, path, "Prefix", strict_prefix=False, declared=155) == 155
    assert source_priority(host, "/", "Prefix", strict_prefix=False) == source_priority(
        host, "/", "Prefix", strict_prefix=True
    )
    with pytest.raises(ValueError):
        source_priority(host, path, "Prefix", strict_prefix=None)


def test_path_diff_reports_winning_auth_owner_and_ties_not_just_http_service() -> None:
    from ci.quality.public_path_diff import path_diff

    rows = [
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
    (one,) = report
    assert (
        one["witness"] == "/webhook-probe"
        and one["original"] == [rows[1]]
        and one["candidate"] == [rows[0]]
    )
    assert not path_diff(rows, source_strict=True)
    rows.append({**rows[1], "owner": "site/other"})
    assert any(len(f["candidate"]) == 2 for f in path_diff(rows, source_strict=True))


@pytest.mark.parametrize("path", ["/public/", "/api/v1"])
@pytest.mark.parametrize("priority", [0, 160])
def test_closed_compiler_refuses_non_equivalent_prefix_even_with_priority(
    path: str, priority: int
) -> None:
    from ci.quality.public_path_rule import unchanged_path_matcher

    with pytest.raises(ValueError, match="scope review"):
        unchanged_path_matcher("site.test", path, "Prefix", source_strict=False, declared=priority)
    strict = unchanged_path_matcher(
        "site.test", path, "Prefix", source_strict=True, declared=priority
    )
    assert strict[1] == (priority or len(strict[0]))
    for kind, unchanged in [("Exact", path), ("Prefix", "/")]:
        assert unchanged_path_matcher(
            "site.test", unchanged, kind, source_strict=False
        ) == unchanged_path_matcher("site.test", unchanged, kind, source_strict=True)


def test_host_compilation_does_not_return_fallback_without_blocked_specific_route() -> None:
    from ci.quality.public_path_rule import unchanged_host_matchers

    paths = [("/", "Prefix", 10), ("/public/", "Prefix", 155)]
    with pytest.raises(ValueError, match="scope review"):
        unchanged_host_matchers("site.test", paths, source_strict=False)
    assert len(unchanged_host_matchers("site.test", paths, source_strict=True)) == 2


def test_same_ref_body_changes_are_visible_without_dumping_contents() -> None:
    catalog, objects = fixture()
    before = inventory(catalog, objects)
    assert not before["errors"]
    objects[3]["spec"]["forwardAuth"]["address"] = "https://site.test/other-auth"
    objects[4]["spec"]["serverName"] = "other.test"
    after = inventory(catalog, objects)
    assert not after["errors"]
    old, new = before["routes"][0], after["routes"][0]
    assert (
        old["middlewareBodies"] != new["middlewareBodies"]
        and old["transportDigest"] != new["transportDigest"]
    )
    assert old["middlewares"] == new["middlewares"] and old["transport"] == new["transport"]
    assert "other-auth" not in str(after) and "other.test" not in str(after)


@pytest.mark.parametrize("change", ["trust", "chain", "transport-option", "middleware-option"])
def test_unrehearsed_crd_shapes_block_route_comparison(change: str) -> None:
    catalog, objects = fixture()
    if change == "trust":
        objects[3]["spec"]["forwardAuth"]["trustForwardHeader"] = True
    elif change == "chain":
        objects[3]["spec"] = {"chain": {"middlewares": [{"name": "unknown"}]}}
    elif change == "middleware-option":
        objects[3]["spec"]["forwardAuth"]["authResponseHeaders"] = ["X-Fixture"]
    else:
        objects[4]["spec"]["rootCAsSecrets"] = ["some-ca"]
    assert inventory(catalog, objects)["errors"]


def test_unnamed_service_port_must_match_numeric_target_not_frontend() -> None:
    catalog, objects = fixture()
    target = objects[0]["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    target["port"] = {"number": 443}
    port = objects[1]["spec"]["ports"][0]
    del port["name"]
    del objects[2]["ports"][0]["name"]
    assert not inventory(catalog, objects)["errors"]
    objects[2]["ports"][0]["port"] = 443
    assert inventory(catalog, objects)["errors"]
    del port["targetPort"]
    assert not inventory(catalog, objects)["errors"]


def test_malformed_path_does_not_become_catchall() -> None:
    from ci.quality.public_path_rule import path_rule

    with pytest.raises(ValueError, match="unsupported public path"):
        path_rule("site.test", None, "Prefix")


def test_malformed_service_port_is_not_a_ready_target() -> None:
    catalog, objects = fixture()
    del objects[1]["spec"]["ports"][0]["port"]
    report = inventory(catalog, objects)
    assert not report["routes"] and any("malformed Service port" in e for e in report["errors"])


def test_named_target_uses_slice_resolution_not_frontend_port() -> None:
    catalog, objects = fixture()
    objects[1]["spec"]["ports"][0]["targetPort"] = "tls-listener"
    assert not inventory(catalog, objects)["errors"]
    objects[2]["ports"][0]["name"] = "tls-listener"
    assert inventory(catalog, objects)["errors"]  # Must name Service port, not targetPort.


def test_malformed_duplicate_port_cannot_disappear_during_name_lookup() -> None:
    catalog, objects = fixture()
    objects[1]["spec"]["ports"].append({"name": "secure", "port": "443"})
    report = inventory(catalog, objects)
    assert not report["routes"] and any("malformed Service port" in e for e in report["errors"])


def test_closed_backend_uses_schoolbot_owner_service_and_verified_pod_destinations() -> None:
    import copy
    import subprocess
    from ipaddress import IPv4Network

    import yaml

    from ci.quality.closed_root_backend import servers
    from ci.quality.public_web import ROOT

    args = [
        "helm",
        "template",
        "schoolbot",
        str(ROOT / "charts/schoolbot"),
        "-n",
        "schoolbot",
        "-f",
        str(ROOT / "deploy/schoolbot/values.yaml"),
    ]
    docs = list(yaml.safe_load_all(subprocess.check_output(args, text=True)))
    (svc,) = [d for d in docs if d and d["kind"] == "Service"]
    svc["metadata"].update(namespace="schoolbot", uid="fixture-service")
    selector = svc["spec"]["selector"]
    ns = "schoolbot"
    addr = "10.42.8.9"
    pod = {
        "kind": "Pod",
        "metadata": {
            "uid": "fixture-pod",
            "name": "fixture",
            "namespace": ns,
            "labels": selector.copy(),
        },
        "spec": {},
        "status": {
            "phase": "Running",
            "podIP": addr,
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }
    sl = {
        "kind": "EndpointSlice",
        "addressType": "IPv4",
        "metadata": {
            "namespace": ns,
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
        "ports": [{"name": "http", "port": 8000}],
        "endpoints": [
            {
                "addresses": [addr],
                "conditions": {"ready": True},
                "targetRef": {
                    "kind": "Pod",
                    "namespace": ns,
                    "name": "fixture",
                    "uid": "fixture-pod",
                },
            }
        ],
    }
    svc["spec"]["clusterIP"] = "10.43.1.2"

    def build(service, slice_, pod_):
        return servers(
            service,
            [slice_],
            [pod_],
            expected=(ns, "schoolbot", 80),
            pod_network=IPv4Network("10.42.0.0/16"),
        )

    assert build(svc, sl, pod) == [{"url": f"http://{addr}:8000"}]
    missing_ip = copy.deepcopy(pod)
    del missing_ip["status"]["podIP"]
    with pytest.raises(ValueError, match="missing observed Pod IP"):
        build(svc, sl, missing_ip)
    with pytest.raises(ValueError, match="duplicate Pod UID"):
        servers(
            svc,
            [sl],
            [pod, pod],
            expected=(ns, "schoolbot", 80),
            pod_network=IPv4Network("10.42.0.0/16"),
        )
    for case in (
        "ref",
        "address",
        "port",
        "phase",
        "unready",
        "wrong-service",
        "wrong-owner",
        "hostnet",
        "terminating",
        "selector",
        "transport",
        "manager",
    ):
        service, slice_, pod_ = copy.deepcopy([svc, sl, pod])
        ep = slice_["endpoints"][0]
        if case == "ref":
            ep["targetRef"]["uid"] = "other"
        elif case == "address":
            ep["addresses"] = ["10.42.8.10"]
        elif case == "port":
            slice_["ports"][0]["port"] = 80
        elif case == "phase":
            pod_["status"]["phase"] = "Succeeded"
        elif case == "unready":
            pod_["status"]["conditions"] = []
        elif case == "wrong-service":
            slice_["metadata"]["labels"]["kubernetes.io/service-name"] = "other"
        elif case == "wrong-owner":
            slice_["metadata"]["ownerReferences"][0]["uid"] = "previous"
        elif case == "hostnet":
            pod_["spec"]["hostNetwork"] = True
        elif case == "terminating":
            ep["conditions"]["terminating"] = True
        elif case == "selector":
            pod_["metadata"]["labels"] = {}
        elif case == "transport":
            service["metadata"]["annotations"] = {
                "traefik.ingress.kubernetes.io/service.serversscheme": "https"
            }
        else:
            slice_["metadata"]["labels"]["endpointslice.kubernetes.io/managed-by"] = "manual"
        with pytest.raises(ValueError):
            build(service, slice_, pod_)


def test_router_logging_and_tracing_suppression_is_not_confused_with_inheritance() -> None:
    catalog, items = fixture()
    ann = items[0]["metadata"]["annotations"]
    prefix = PREFIX + "router.observability."

    def report():
        return inventory(catalog, items)

    assert report()["routes"][0]["observability"] == {}
    ann.update(
        {
            prefix + "accesslogs": "false",
            prefix + "tracing": "false",
            prefix + "metrics": "true",
        }
    )
    result = report()
    assert not result["errors"]
    assert result["routes"][0]["observability"] == {
        "accessLogs": False,
        "tracing": False,
        "metrics": True,
    }
    for key, value in [
        (prefix + "AccessLogs", "true"),
        (prefix + "unknown", "false"),
        (prefix + "tracing", "no"),
        (prefix + "metrics", False),
        (prefix[:-1], "false"),
    ]:
        before = dict(ann)
        ann[key] = value
        assert any("unsupported router observability" in e for e in report()["errors"])
        ann.clear()
        ann.update(before)


def test_path_diff_preserves_source_priority_for_overlapping_exact_route() -> None:
    """Expanding Prefix syntax must not outrank an overlapping Exact router."""
    from ci.quality.public_path_diff import path_diff
    from ci.quality.public_path_rule import source_priority

    prefix = {
        "host": "site.test", "path": "/api", "pathType": "Prefix",
        "owner": "site/api", "service": "site/api", "priority": None,
    }
    exact = {
        **prefix, "path": "/api/probe/x", "pathType": "Exact",
        "owner": "site/login", "service": "site/login",
    }
    # The candidate's longer segment-aware expression would invert precedence
    # if its length were accidentally used instead of the original priority.
    old_prefix = source_priority("site.test", "/api", "Prefix", strict_prefix=False)
    new_prefix = source_priority("site.test", "/api", "Prefix", strict_prefix=True)
    exact_priority = source_priority("site.test", "/api/probe/x", "Exact", strict_prefix=False)
    assert old_prefix < exact_priority < new_prefix
    report = path_diff([prefix, exact], source_strict=False)
    assert all(row["witness"] != "/api/probe/x" for row in report)
    assert any(row["witness"] == "/api-probe" for row in report)
    # An explicit tie must remain visible even when both policies agree.
    exact["priority"] = str(old_prefix)
    report = path_diff([prefix, exact], source_strict=False)
    tie = next(row for row in report if row["witness"] == "/api/probe/x")
    assert len(tie["original"]) == len(tie["candidate"]) == 2


@pytest.mark.parametrize("serving,accepted", [(False, False), (True, True), (None, False)])
def test_explicit_serving_condition_must_agree_with_readiness(serving, accepted) -> None:
    catalog, objects = fixture()
    objects[2]["endpoints"][0]["conditions"]["serving"] = serving
    report = inventory(catalog, objects)
    assert report["routes"][0]["readyEndpoint"] is accepted
    assert bool(report["errors"]) is not accepted
