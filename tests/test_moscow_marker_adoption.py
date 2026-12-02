from ci.quality import moscow_marker_adoption as m


def test_absence_stops_before_route_read():
    calls = []
    assert m.observe("1" * 40, lambda *args: calls.append(args)) == "child-absent"
    assert calls == [("argocd", "application.argoproj.io")]


def test_off_is_a_revision_bound_control_plane_result_only():
    rev = "a" * 40
    rows = [
        dict(group=g, kind=k, name=n, namespace=m.NS, status="Synced")
        for g, k, n in m.RESOURCES
    ]
    app = {
        "spec": {
            "project": "default",
            "source": {
                "repoURL": "https://github.com/alchemmist/homelab.git",
                "targetRevision": "main",
                "path": "deploy/moscow-ingress-canary",
            },
            "destination": {
                "namespace": m.NS,
                "server": "https://kubernetes.default.svc",
            },
            "syncPolicy": {"automated": {"prune": False, "selfHeal": True}},
        },
        "status": {
            "sync": {"revision": rev, "status": "Synced"},
            "health": {"status": "Healthy"},
            "resources": rows,
        },
    }
    route = {
        "metadata": {
            "namespace": m.NS,
            "name": m.NAME,
            "labels": {"homelab.alchemmist.xyz/moscow-rehearsal": "true"},
            "annotations": {"kubernetes.io/ingress.class": "traefik-moscow"},
        },
        "spec": {
            "entryPoints": ["web"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": m.OFF,
                    "services": [{"name": m.NAME, "port": 80}],
                }
            ],
        },
    }

    def read(ns, kind):
        return app if ns == "argocd" else route

    assert m.observe(rev, read) == "off-control-plane-observed"
    assert m.observe("b" * 40, read) == "reconciliation-unconfirmed"
    route["spec"]["routes"][0]["match"] = m.OFF.split(" && !")[0]
    assert m.observe(rev, read) == "route-not-reviewed-off-spec"
    rows.pop()
    assert m.observe(rev, read) == "inventory-mismatch"


def test_backend_requires_live_service_and_pod_identity_not_reused_names():
    meta = {"namespace": m.NS, "name": m.NAME, "uid": "svc"}
    port = {"name": "http", "protocol": "TCP", "port": 18081}
    svc = {
        "metadata": meta,
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": m.NAME},
            "ports": [{**port, "port": 80, "targetPort": "http"}],
        },
    }
    owner = {
        "kind": "Service",
        "apiVersion": "v1",
        "name": m.NAME,
        "uid": "svc",
        "controller": True,
    }
    ref = {"kind": "Pod", "namespace": m.NS, "name": "marker", "uid": "pod"}
    e = {
        "targetRef": ref,
        "addresses": ["10.0.0.3"],
        "conditions": {"ready": True},
        "nodeName": "socrat-4",
    }
    slices = {
        "items": [
            {
                "metadata": {
                    "namespace": m.NS,
                    "labels": {"kubernetes.io/service-name": m.NAME},
                    "ownerReferences": [owner],
                },
                "endpoints": [e],
                "ports": [port],
            }
        ]
    }
    pod = {
        "metadata": {**ref, "labels": {"app": m.NAME}},
        "spec": {"nodeName": "socrat-4"},
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
            "podIP": "10.0.0.3",
        },
    }

    def seen():
        return m.backend_uid(svc, slices, {"items": [pod]})

    assert seen() == "pod"
    for mapping, key, value in [
        (owner, "uid", "old-service"),
        (ref, "uid", "old-pod"),
        (e, "addresses", ["10.0.0.4"]),
        (e["conditions"], "ready", False),
        (pod["spec"], "nodeName", "socrat-2"),
    ]:
        old = mapping[key]
        mapping[key] = value
        assert seen() is None
        mapping[key] = old
    slices["items"].append(slices["items"][0])
    assert seen() is None


def test_private_wire_needs_both_controls_and_exact_http_responses():
    from ci.quality import moscow_marker_wire as wire

    sequence = [
        (200, wire.TITLE),
        (404, b"404 page not found\n"),
        (404, b"404 page not found\n"),
        (200, wire.TITLE),
    ]
    calls = []

    def run(values):
        iterator = iter(values)

        def request(*args):
            calls.append(args)
            return next(iterator)

        return wire.observe(request)

    assert run(sequence) == "private-off-responses-observed"
    assert calls == [
        (wire.BLOG, "/", True, 262144),
        (wire.MARKER, "/ingress-check", False, 64),
        (wire.MARKER, "/ingress-check/", False, 64),
        (wire.BLOG, "/", True, 262144),
    ]
    for index, value in enumerate(sequence):
        drift = sequence.copy()
        drift[index] = (value[0], b"different route")
        assert run(drift) != "private-off-responses-observed"
