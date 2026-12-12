"""Retired IdP gateway must not reappear or alter VPN transports."""

import subprocess
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def render(*args: str) -> list[dict[str, object]]:
    """Render the gateway chart with the passed reviewed option strings."""
    return [
        d
        for d in yaml.safe_load_all(
            subprocess.check_output(
                [
                    "helm",
                    "template",
                    "traefik-edge",
                    str(ROOT / "charts/traefik-edge"),
                    "-n",
                    "traefik-edge",
                    *args,
                ],
                text=True,
            )
        )
        if d
    ]


def test_native_panel_and_vpn_transports_keep_exact_backends() -> None:
    """Require VPN ingress paths to keep their chart backends.

    vpnTransit.enforce reroutes the trojan backend out of the shared VPN ingress
    and into the reviewed Moscow-transit ingress, which stays reachable only
    through the Moscow-only ipAllowList middleware.
    """
    objects = render()
    route = next(
        o
        for o in objects
        if isinstance(m := o["metadata"], dict)
        and o["kind"] == "Ingress"
        and m["name"] == "traefik-edge-vpn"
    )
    values = yaml.safe_load((ROOT / "charts/traefik-edge/values.yaml").read_text())
    spec = route["spec"]
    assert isinstance(spec, dict)
    rules = spec["rules"]
    assert isinstance(rules, list)
    paths = rules[0]["http"]["paths"]
    shared_routes = [v for v in values["routes"] if v["name"] != "trojan"]
    assert len(paths) == len(shared_routes)
    for p, v in zip(paths, shared_routes, strict=True):
        assert p["path"] == v["path"]
        assert p["pathType"] == v["pathType"]
        assert p["backend"]["service"] == {
            "name": "traefik-edge-" + v["name"],
            "port": {"number": v["port"]},
        }
    trojan = next(v for v in values["routes"] if v["name"] == "trojan")
    transit = next(
        o
        for o in objects
        if isinstance(m := o["metadata"], dict)
        and o["kind"] == "Ingress"
        and m["name"] == "traefik-edge-trojan-transit"
    )
    transit_doc = transit
    annotations = cast("dict[str, object]", transit_doc["metadata"])["annotations"]
    annotation_map = cast("dict[str, object]", annotations)
    assert annotation_map["traefik.ingress.kubernetes.io/router.middlewares"] == (
        "argocd-traefik-edge-vpn-msk-only@kubernetescrd"
    )
    transit_spec = cast("dict[str, object]", transit_doc["spec"])
    transit_rules = cast("list[object]", transit_spec["rules"])
    first_rule = cast("dict[str, object]", transit_rules[0])
    transit_http = cast("dict[str, object]", first_rule["http"])
    transit_paths = cast("list[object]", transit_http["paths"])
    assert transit_paths == [
        {
            "path": trojan["path"],
            "pathType": "Exact",
            "backend": {
                "service": {
                    "name": "traefik-edge-trojan",
                    "port": {"number": 32087},
                }
            },
        }
    ]
    assert not any(
        isinstance(o["metadata"], dict) and o["metadata"]["name"] == "traefik-edge-panel-auth"
        for o in objects
    )


def test_retired_auth_override_is_rejected() -> None:
    """Require the retired panel-gateway override to be rejected."""
    with pytest.raises(subprocess.CalledProcessError):
        render("--set", "panelGateway.enabled=true")


def test_retired_controller_cannot_provision_or_apply() -> None:
    """Require the retired controller to fail before it can provision."""
    source = ROOT / "ansible/roles/identity_integrations/files/xui_gateway.py"
    p = subprocess.run(["python3", str(source)], capture_output=True, text=True, check=False)
    assert p.returncode != 0
    assert "retired" in p.stderr
    assert not (ROOT / "deploy/xui-auth-gateway").exists()
    assert not (ROOT / "deploy/identity/xui-panel.json").exists()


def test_private_backend_firewall_is_not_removed_with_auth_proxy() -> None:
    """Require the private backend firewall to keep its reject rule."""
    rules = (ROOT / "deploy/xui-auth-gateway-host/rules.nft").read_text()
    assert "tcp dport 18082 reject with tcp reset" in rules
    assert "flush ruleset" not in rules
    assert "hook forward" not in rules
