"""Offline shape checks; no listeners or production certificate reads."""

import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ci.quality.closed_monori_dispatcher import fixture
from ci.quality.closed_root_backend import entries, view

ROOT = Path(__file__).resolve().parents[1]


def test_combined_dispatcher(tmp_path: Path) -> None:
    """Render the monori and www pair into one closed offline dispatcher."""

    def render(chart: str, namespace: str, *args: str) -> "list[dict[str, object]]":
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
        if view(d["metadata"])["name"] == "moscow-tcp-443"
    )
    blog = render("blog", "blog", "-f", str(ROOT / "deploy/blog/values.yaml"))
    monori = render("monori", "monori", "--set", "publicWebHost=monori.alchemmist.xyz")

    def select(docs: "list[dict[str, object]]", kind: str) -> "dict[str, object]":
        return next(
            d
            for d in docs
            if d["kind"] == kind and view(d["metadata"])["name"] in ("blog", "monori")
        )

    b, bs = select(blog, "Ingress"), select(blog, "Service")
    m, ms = select(monori, "Ingress"), select(monori, "Service")
    for i, svc in enumerate((bs, ms), 1):
        spec = view(svc["spec"])
        spec.update(type="ClusterIP", clusterIP=f"10.43.1.{i}")
        view(entries(spec["ports"])[0])["protocol"] = "TCP"
    out = fixture(route, b, bs, m, ms)
    inputs = []
    for name, document in zip(
        ("route", "blog", "blog-service", "ingress", "service"),
        (route, b, bs, m, ms),
        strict=True,
    ):
        path = tmp_path / (name + ".yaml")
        path.write_text(yaml.safe_dump(document))
        inputs.append(str(path))
    rendered = subprocess.check_output(
        [sys.executable, "-m", "ci.quality.closed_monori_dispatcher", *inputs],
        cwd=ROOT,
    )
    assert yaml.safe_load(rendered) == out
    frontend = select(monori, "Deployment")
    pod_spec = view(view(view(frontend["spec"])["template"])["spec"])
    container = view(entries(pod_spec["containers"])[0])
    assert entries(container["ports"]) == [{"name": "http", "containerPort": 8000}]
    assert view(entries(view(ms["spec"])["ports"])[0])["targetPort"] == "http"

    tls = view(out["tls"])
    certificates = entries(tls["certificates"])
    assert certificates == [
        {"certFile": "/fixture/www.crt", "keyFile": "/fixture/www.key"},
        {"certFile": "/fixture/monori.crt", "keyFile": "/fixture/monori.key"},
    ]
    assert set(view(view(out["http"])["routers"])) == {"www", "monori"}
    assert view(view(tls["options"])["default"])["sniStrict"] is True
    assert all(
        isinstance(entry, dict)
        and isinstance(entry["keyFile"], str)
        and entry["keyFile"].startswith("/fixture/")
        for entry in certificates
    )
    vpn = view(view(view(out["tcp"])["routers"])["vpn"])
    assert view(vpn["tls"]) == {"passthrough": True}
    for selector in ({"app": "monori-back"}, {}, {"app": "monori", "extra": "label"}):
        bad = copy.deepcopy(ms)
        view(bad["spec"])["selector"] = selector
        with pytest.raises(ValueError, match="frontend Service"):
            fixture(route, b, bs, m, bad)
    bad = copy.deepcopy(m)
    rule = view(entries(view(bad["spec"])["rules"])[0])
    rule["host"] = "*.alchemmist.xyz"
    with pytest.raises(ValueError, match="route changed"):
        fixture(route, b, bs, bad, ms)
