"""Exercise real owner inputs, not mocked adapter imports."""

import yaml

from services.public_entry import route_cli


def test_four_owner_bundle(capsys):
    assert (
        route_cli.main([part for o in route_cli.OWNERS for part in ("--owner", o)]) == 0
    )
    http = yaml.safe_load(capsys.readouterr().out)["http"]
    assert set(http) == {"routers", "services"}
    routes = http["routers"]
    assert len(routes) == 4
    for router in routes.values():
        assert router["entryPoints"] == ["websecure"] and router["tls"] == {}
        assert router["priority"] == len(router["rule"].encode())


def test_late_owner_drift_does_not_emit_partial_bundle(capsys, monkeypatch):
    original = route_cli.owner_render
    monkeypatch.setattr(
        route_cli,
        "owner_render",
        lambda *, owner: [] if owner == "monori" else original(owner=owner),
    )
    assert route_cli.main(["--owner", "blog", "--owner", "monori"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Rejected owner monori (ValueError); no routes emitted.\n"
