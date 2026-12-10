"""Check the private regional passthrough candidate without deploying host services."""

from pathlib import Path

import pytest
from jinja2 import Environment, StrictUndefined, UndefinedError

TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "ansible/templates/private-kubernetes-api-candidate.cfg.j2"
)


def render(**variables: str) -> str:
    """Use strict undefined handling to exercise the exact inventory allowlists."""
    env = Environment(autoescape=False, undefined=StrictUndefined)  # noqa: S701 - haproxy cfg
    env.filters["mandatory"] = str
    return env.from_string(TEMPLATE.read_text()).render(**variables)


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("socrat-0", "10.250.0.1"),
        ("socrat-4", "10.250.0.40"),
        ("socrat-2", "10.250.0.2"),
    ],
)
@pytest.mark.parametrize(
    ("peer", "source"), [("socrat-3", "10.250.0.5/32"), ("socrat-5", "10.250.0.41/32")]
)
def test_source_restricted_passthrough(host: str, address: str, peer: str, source: str) -> None:
    """Require one WG bind, one approved source and three verified health targets."""
    lines = [
        line.strip()
        for line in render(inventory_hostname=host, private_api_canary_peer=peer).splitlines()
    ]
    assert "lua-load /etc/private-api/first-ready.lua" in lines
    assert "tcp-request content reject unless { lua.regional_first_ready -m int 1 }" in lines
    assert [line for line in lines if line.startswith("bind ")] == [f"bind {address}:16443"]
    assert f"tcp-request connection reject unless {{ src {source} }}" in lines
    assert {line for line in lines if line.startswith("server ")} == {
        "server socrat-0 10.250.0.1:6443",
        "server socrat-1 10.250.0.3:6443",
        "server socrat-5 10.250.0.41:6443",
    }
    check = next(line for line in lines if line.startswith("default-server "))
    assert "no-ssl-reuse" in check.split()
    assert (
        "check-sni api.socrat.alchemmist.xyz verify required verifyhost api.socrat.alchemmist.xyz"
        in check
    )
    assert "ca-file /etc/private-api/cluster-ca.pem crt /etc/private-api/readyz-client.pem" in check


@pytest.mark.parametrize(
    "variables",
    [
        {"inventory_hostname": "socrat-0"},
        {"inventory_hostname": "socrat-0", "private_api_canary_peer": "0.0.0.0/0"},
        {"inventory_hostname": "socrat-1", "private_api_canary_peer": "socrat-3"},
    ],
)
def test_reject_unknown_inventory(variables: "dict[str, str]") -> None:
    """Never substitute an empty bind or a free-form source CIDR."""
    with pytest.raises(UndefinedError):
        render(**variables)
