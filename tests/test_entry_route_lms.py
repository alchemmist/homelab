"""Offline owner-render checks for the LMS file-provider adapter."""

import copy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.lms import compile_route


def test_owner_render_and_authentication_drift():
    objects = owner_render(owner="lms")
    catalog = yaml.safe_load(CATALOG.read_text())
    fragment = compile_route(objects, catalog)
    assert fragment["http"]["services"]["lms-native"]["loadBalancer"]["servers"] == [
        {"url": "http://lms.lms.svc.cluster.local:80"}
    ]
    drift = copy.deepcopy(objects)
    deployment = next(
        d for d in drift if d["kind"] == "Deployment" and d["metadata"]["name"] == "lms"
    )
    env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
    next(e for e in env if e["name"] == "LMS_AUTH_MODE")["value"] = "disabled"
    with pytest.raises(ValueError):
        compile_route(drift, catalog)
    ingress = next(d for d in objects if d["kind"] == "Ingress")
    ingress["spec"]["rules"][0]["http"]["paths"][0]["path"] = "/subset"
    with pytest.raises(ValueError):
        compile_route(objects, catalog)
