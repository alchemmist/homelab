"""Offline owner-render checks for the LMS file-provider adapter."""

import copy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.lms import compile_route
from tests.support.entry_route_view import (
    Doc,
    container_of,
    env_of,
    first_env,
    load_balancer_of,
    metadata_name,
    path_of,
    router_of,
    secret_ref,
)


def lms_deployment(documents: list[Doc]) -> Doc:
    """Select the reviewed LMS Deployment document."""
    return next(
        document
        for document in documents
        if document["kind"] == "Deployment" and metadata_name(document) == "lms"
    )


def test_owner_render_and_authentication_drift() -> None:
    objects = owner_render(owner="lms")
    catalog = yaml.safe_load(CATALOG.read_text())
    fragment = compile_route(objects, catalog)
    load_balancer = load_balancer_of(fragment, "lms-native")
    assert load_balancer["servers"] == [{"url": "http://lms.lms.svc.cluster.local:80"}]
    assert load_balancer["passHostHeader"] is True
    assert router_of(fragment, "lms-native")["service"] == "lms-native"
    drift = copy.deepcopy(objects)
    first_env(container_of(lms_deployment(drift)), "LMS_AUTH_MODE")["value"] = "disabled"
    with pytest.raises(ValueError, match="unreviewed LMS authentication"):
        compile_route(drift, catalog)
    ingress = next(document for document in objects if document["kind"] == "Ingress")
    path_of(ingress, 0)["path"] = "/subset"
    with pytest.raises(ValueError, match="unreviewed LMS owner"):
        compile_route(objects, catalog)


@pytest.mark.parametrize("drift", ["extra", "db", "bulk"])
def test_unreviewed_env_reference_fails(drift: str) -> None:
    objects = owner_render(owner="lms")
    container = container_of(lms_deployment(objects))
    if drift == "bulk":
        container["envFrom"] = [{"secretRef": {"name": "other"}}]
    elif drift == "db":
        secret_ref(first_env(container, "LMS_DATABASE_URL"))["name"] = "other"
    else:
        env_of(container).append(
            {
                "name": "UNREVIEWED",
                "valueFrom": {"configMapKeyRef": {"name": "other", "key": "extra"}},
            }
        )
    with pytest.raises(ValueError, match="unreviewed LMS environment reference"):
        compile_route(objects, yaml.safe_load(CATALOG.read_text()))
