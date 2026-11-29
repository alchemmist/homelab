"""Offline owner render and fail-closed translation evidence."""

import copy
import subprocess
from pathlib import Path

import pytest
import yaml

from services.public_entry.routes.monori import compile_route

ROOT = Path(__file__).resolve().parents[1]


def test_owner_render_and_drift():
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
    objects = [o for o in yaml.safe_load_all(rendered) if o]
    catalog = yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())
    result = compile_route(objects, catalog)
    assert result["http"]["services"]["monori-frontend"]["loadBalancer"]["servers"] == [
        {"url": "http://monori.monori.svc.cluster.local:80"}
    ]
    drift = copy.deepcopy(objects)
    (ingress,) = [
        o for o in drift if o["kind"] == "Ingress" and o["metadata"]["name"] == "monori"
    ]
    ingress["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"] = (
        "back"
    )
    with pytest.raises(ValueError):
        compile_route(drift, catalog)
