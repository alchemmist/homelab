"""Offline owner render and fail-closed translation evidence."""

import copy
import importlib
import re
import subprocess
from pathlib import Path
from typing import cast

import pytest
import yaml

from services.public_entry.routes.monori import compile_route
from tests.support.entry_route_view import (
    Doc,
    load_balancer_of,
    metadata_name,
    path_of,
    router_of,
)

ROOT = Path(__file__).resolve().parents[2]

CAUSE = "synthetic validator reason"


def render_monori() -> list[Doc]:
    """Helm-render the reviewed Monori release with its pinned public host."""
    rendered = subprocess.run(
        [
            "helm",
            "template",
            "monori",
            str(ROOT / "charts/monori"),
            "--namespace",
            "monori",
            "--set",
            "publicWebHost=monori.alchemmist.xyz",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [o for o in yaml.safe_load_all(rendered) if o]


def test_owner_render_and_drift() -> None:
    objects = render_monori()
    catalog = yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())
    result = compile_route(objects, catalog)
    load_balancer = load_balancer_of(result, "monori-frontend")
    assert load_balancer["servers"] == [{"url": "http://monori.monori.svc.cluster.local:80"}]
    assert load_balancer["passHostHeader"] is True
    assert router_of(result, "monori-frontend")["service"] == "monori-frontend"
    drift = copy.deepcopy(objects)
    (ingress,) = [
        document
        for document in drift
        if document["kind"] == "Ingress" and metadata_name(document) == "monori"
    ]
    backend = cast("Doc", path_of(ingress, 0)["backend"])
    cast("Doc", backend["service"])["name"] = "back"
    with pytest.raises(ValueError, match="Monori frontend owner contract not admitted"):
        compile_route(drift, catalog)


def test_validator_error_preserved_for_library_but_not_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep the synthetic adapter failure pinned on both sides.

    CAUSE pins the exact text injected and asserted, so the
    CLI check cannot pass on a reason other than the one
    raised.
    """
    route_cli = importlib.import_module("services.public_entry.route_cli")
    monori = importlib.import_module("services.public_entry.routes.monori")

    def reject(*args: object, **kwargs: object) -> bool:
        """Fail from the adapter's admission collaborator with one synthetic reason."""
        _ = args, kwargs
        raise ValueError(CAUSE)

    monkeypatch.setattr(monori, "eligible", reject)
    with pytest.raises(ValueError, match=re.compile(rf"^{re.escape(CAUSE)}$")):
        monori.compile_route([], {})
    assert route_cli.main(["--owner", "monori"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Rejected owner monori (ValueError); no routes emitted.\n"
