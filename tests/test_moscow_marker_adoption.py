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
