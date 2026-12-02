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


@pytest.mark.parametrize("drift", ["extra", "db", "bulk"])
def test_unreviewed_env_reference_fails(drift):
    objects = owner_render(owner="lms")
    deployment = next(
        o
        for o in objects
        if o["kind"] == "Deployment" and o["metadata"]["name"] == "lms"
    )
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    if drift == "bulk":
        container["envFrom"] = [{"secretRef": {"name": "other"}}]
    elif drift == "db":
        next(e for e in container["env"] if e["name"] == "LMS_DATABASE_URL")[
            "valueFrom"
        ]["secretKeyRef"]["name"] = "other"
    else:
        container["env"].append(
            {
                "name": "UNREVIEWED",
                "valueFrom": {"configMapKeyRef": {"name": "other", "key": "extra"}},
            }
        )
    with pytest.raises(ValueError):
        compile_route(objects, yaml.safe_load(CATALOG.read_text()))
