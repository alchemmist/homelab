"""Offline shape checks; no listeners or production certificate reads."""

import copy
import subprocess
from pathlib import Path

import pytest
import yaml

from ci.quality.closed_monori_dispatcher import fixture

ROOT = Path(__file__).resolve().parents[1]


def test_combined_dispatcher():
    def render(chart, namespace, *args):
        return [
            d
            for d in yaml.safe_load_all(
                subprocess.check_output(
                    [
                        "helm",
                        "template",
                        chart,
                        str(ROOT / "charts" / chart),
                        "-n",
                        namespace,
                        *args,
                    ]
                )
            )
            if d
        ]

    route = next(
        d
        for d in render("traefik-moscow", "traefik-moscow", "--set", "rehearsal=true")
        if d["metadata"]["name"] == "moscow-tcp-443"
    )
    blog = render("blog", "blog", "-f", str(ROOT / "deploy/blog/values.yaml"))
    monori = render("monori", "monori", "--set", "publicWebHost=monori.alchemmist.xyz")

    def select(docs, kind):
        return next(
            d
            for d in docs
            if d["kind"] == kind and d["metadata"]["name"] in ("blog", "monori")
        )

    b, bs = select(blog, "Ingress"), select(blog, "Service")
    m, ms = select(monori, "Ingress"), select(monori, "Service")
    for i, svc in enumerate((bs, ms), 1):
        svc["spec"].update(type="ClusterIP", clusterIP=f"10.43.1.{i}")
        svc["spec"]["ports"][0]["protocol"] = "TCP"
    out = fixture(route, b, bs, m, ms)
    assert set(out["http"]["routers"]) == {"www", "monori"}
    assert out["tls"]["options"]["default"]["sniStrict"] is True
    assert all(c["keyFile"].startswith("/fixture/") for c in out["tls"]["certificates"])
    assert out["tcp"]["routers"]["vpn"]["tls"] == {"passthrough": True}
    for selector in ({"app": "monori-back"}, {}, {"app": "monori", "extra": "label"}):
        bad = copy.deepcopy(ms)
        bad["spec"]["selector"] = selector
        with pytest.raises(ValueError, match="frontend Service"):
            fixture(route, b, bs, m, bad)
    bad = copy.deepcopy(m)
    bad["spec"]["rules"][0]["host"] = "*.alchemmist.xyz"
    with pytest.raises(ValueError, match="route changed"):
        fixture(route, b, bs, bad, ms)
