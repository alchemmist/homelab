"""Tests for public web access through the entry charts."""

import copy
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from tests.support.public_entry_contract import CHARTS, chart_values, public_entry, render

EXPECTED_OTHER_INGRESSES = 7
EXPECTED_PUBLIC_ENTRIES = 2

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "public_web_access", ROOT / "ansible/scripts/public-web-access.py"
)
assert spec is not None
assert spec.loader is not None
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered manifest mapping to its typed document."""
    return cast("dict[str, object]", value)


def _s(value: object) -> str:
    """Narrow one rendered manifest scalar to its string value."""
    return cast("str", value)


def state() -> dict[str, object]:
    return {
        "flows": [
            {"slug": "default-authentication-flow", "pk": "auth"},
            {"slug": "default-provider-authorization-implicit-consent", "pk": "grant"},
            {"slug": "default-provider-invalidation-flow", "pk": "logout"},
        ],
        "flowbindings": [{"target": "auth", "stage": "mfa"}],
        "mfa": [{"pk": "mfa", "not_configured_action": "configure"}],
        "apps": [{"slug": "grafana", "pk": "native", "policy_engine_mode": "any"}],
        "providers": [],
        "groups": [
            {
                "pk": "reader",
                "name": "app-grafana-viewer",
                "is_superuser": False,
                "parents": [],
                "roles": [],
            }
        ],
        "bindings": [
            {
                "target": "native",
                "group": "reader",
                "enabled": True,
                "failure_result": False,
            }
        ],
        "outposts": [
            {
                "pk": "embedded",
                "managed": "goauthentik.io/outposts/embedded",
                "providers": [99],
            }
        ],
    }


def services() -> dict[str, dict[str, str]]:
    return {
        "grafana": {
            "host": "grafana.socrat.alchemmist.xyz",
            "upstream": "http://grafana.monitoring.svc.cluster.local:80",
            "admissionFrom": "grafana",
        }
    }


def test_legacy_proxy_creation_is_retired_without_mutation() -> None:
    s = state()
    before = copy.deepcopy(s)
    with pytest.raises(ValueError, match="retired"):
        m.plan(s, services())
    assert s == before
    assert m.plan(s, {})[0] == []


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s["mfa"][0].update(not_configured_action="skip"),
        lambda s: s["groups"][0].update(parents=["owner"]),
        lambda s: s["bindings"][0].update(negate=True),
        lambda s: s["bindings"][0].update(user="someone"),
        lambda s: s["apps"][0].update(policy_engine_mode="all"),
    ],
)
def test_reject_unsafe_baseline(change: Callable[[dict[str, object]], None]) -> None:
    s = state()
    change(s)
    with pytest.raises(ValueError, match="retired"):
        m.plan(s, services())


def test_no_arbitrary_bypass_or_upstream() -> None:
    for key, value in [
        ("machinePathRegex", "^/"),
        ("upstream", "https://example.org"),
        ("host", "grafana.example.org"),
    ]:
        v = services()
        v["grafana"][key] = value
        with pytest.raises(ValueError, match="retired"):
            m.plan(state(), v)


def test_no_foreign_provider_adoption() -> None:
    s = state()
    s["providers"] = [{"name": "public-web-grafana", "pk": 7}]
    with pytest.raises(ValueError, match="retired"):
        m.plan(s, services())


def test_catalog_is_empty_and_routes_use_native_or_explicit_public_access() -> None:
    catalog = json.loads((ROOT / "deploy/public-web/services.json").read_text())
    assert catalog == {}
    ingresses = [d for d in render() if d and d["kind"] == "Ingress"]
    new = [d for d in ingresses if _g(d["metadata"])["name"] == "syncthing-browser-oidc-browser"]
    assert len(new) == 1
    assert len(ingresses) - len(new) == EXPECTED_OTHER_INGRESSES
    rules = cast("list[object]", _g(_g(new[0])["spec"])["rules"])
    (rule,) = rules
    assert _g(rule)["host"] == "sync.socrat.alchemmist.xyz"
    paths = cast("list[object]", _g(_g(rule)["http"])["paths"])
    assert _g(_g(_g(paths[0])["backend"])["service"])["name"] == "syncthing-browser-oidc"
    assert all(_g(d["spec"])["tls"] for d in ingresses)
    assert all(
        _g(_g(_g(p)["backend"])["service"])["name"] != "authentik-server"
        for d in ingresses
        for route in cast("list[object]", _g(d["spec"])["rules"])
        for p in cast("list[object]", _g(_g(route)["http"])["paths"])
    )
    for owner in ("open-webui", "litellm", "searxng", "syncthing", "uptime-kuma"):
        for d in render(owner):
            if d["kind"] == "Ingress":
                assert not _s(_g(d["metadata"])["name"]).startswith("public-web-")


def test_public_probe_reuses_migration_owned_addresses() -> None:
    spec = importlib.util.spec_from_file_location(
        "public_entry_check", ROOT / "scripts/check-public-web-entry.py"
    )
    assert spec is not None
    assert spec.loader is not None
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    assert len(c.addresses()) == EXPECTED_PUBLIC_ENTRIES
    assert c.addresses(["109.173.40.247", "109.120.141.97"]) == [
        "109.173.40.247",
        "109.120.141.97",
    ]
    with pytest.raises(ValueError, match="Exactly two distinct"):
        c.addresses(["10.250.0.1", "109.120.141.97"])
    with pytest.raises(ValueError, match="Exactly two distinct"):
        c.addresses(["109.120.141.97", "109.120.141.97"])


RANCHER_DENIAL = "Native Rancher admission is valid only for its exact reviewed backend"
MCP_DENIAL = "Only the token-protected MCP endpoint may bypass interactive SSO"
GRAFANA_DENIAL = "Native Grafana SSO requires the exact password-safe policy proxy"


@pytest.mark.parametrize(
    ("owner", "key", "value", "denial"),
    [
        ("rancher", "service", "unprotected-backend", RANCHER_DENIAL),
        ("rancher", "namespace", "identity", RANCHER_DENIAL),
        ("grafana-mcp", "port", 8080, MCP_DENIAL),
        ("grafana-mcp", "path", "/", MCP_DENIAL),
        ("grafana", "service", "grafana", GRAFANA_DENIAL),
    ],
)
def test_chart_rejects_mislabeled_authorization(
    owner: str, key: str, value: object, denial: str, tmp_path: Path
) -> None:
    import subprocess

    import yaml

    overrides = chart_values(owner)
    routes = public_entry(overrides)["routes"]
    assert isinstance(routes, list)
    targets = [r for r in routes if r["name"] == owner]
    assert len(targets) == 1, f"Missing or ambiguous reviewed {owner} route"
    targets[0][key] = value
    p = tmp_path / "values.yaml"
    p.write_text(yaml.safe_dump(overrides))
    result = subprocess.run(
        ["helm", "template", owner, str(ROOT / CHARTS[owner]), "-f", str(p)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert denial in result.stderr


def test_rancher_public_proxy_denies_local_password_without_changing_private_backend() -> None:
    docs = render("rancher")
    config = _s(
        next(
            _g(x["data"])["nginx.conf"]
            for x in docs
            if x["kind"] == "ConfigMap" and _g(x["metadata"])["name"] == "public-web-rancher-policy"
        )
    )
    assert "~^(POST|PUT|PATCH|DELETE):/v3-public/localProviders(?:/|$) 1;" in config
    assert "if ($deny_local_password) { return 403; }" in config
    assert "http://rancher.cattle-system.svc.cluster.local:80" in config
    assert "proxy_set_header Upgrade $http_upgrade" in config
    assert 'proxy_set_header X-HTTP-Method-Override ""' in config
    d = next(
        x
        for x in docs
        if x["kind"] == "Deployment" and _g(x["metadata"])["name"] == "public-web-rancher-proxy"
    )
    pod = _g(_g(d["spec"])["template"])["spec"]
    containers = cast("list[object]", _g(pod)["containers"])
    c = _g(containers[0])
    assert _g(pod)["automountServiceAccountToken"] is False
    assert _g(_g(pod)["securityContext"])["runAsNonRoot"]
    assert _g(_g(c)["securityContext"])["readOnlyRootFilesystem"]
    assert _g(_g(_g(c)["securityContext"])["capabilities"])["drop"] == ["ALL"]
    assert "@sha256:" in _s(c["image"])
    i = next(
        x
        for x in docs
        if x["kind"] == "Ingress" and _g(x["metadata"])["name"] == "public-web-rancher"
    )
    i_rules = cast("list[object]", _g(i["spec"])["rules"])
    i_paths = cast("list[object]", _g(_g(i_rules[0])["http"])["paths"])
    assert _g(_g(_g(i_paths[0])["backend"])["service"])["name"] == "public-web-rancher-proxy"
