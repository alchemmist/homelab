"""Offline owner-render evidence for the PR Agent file adapter."""

from copy import deepcopy
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_backend import Obj, view
from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.pr_agent import compile_route
from tests.support.entry_route_view import Doc, container_of, load_balancer_of, path_of, router_of


def test_owner_render_and_drift() -> None:
    objects = owner_render(owner="pr-agent")
    catalog = yaml.safe_load(CATALOG.read_text())
    fragment = compile_route(objects, catalog)
    router = router_of(fragment, "pr_agent-root")
    assert router["tls"] == {}
    assert router["entryPoints"] == ["websecure"]
    assert router["rule"] == "Host(`pr-agent.socrat.alchemmist.xyz`) && PathPrefix(`/`)"
    assert router["priority"] == len(router["rule"].encode())
    assert router["service"] == "pr_agent-native"
    assert load_balancer_of(fragment, "pr_agent-native") == {
        "passHostHeader": True,
        "servers": [{"url": "http://pr-agent.pr-agent.svc.cluster.local:80"}],
    }
    with pytest.raises(ValueError, match="PR Agent owner inputs"):
        compile_route(objects, {})
    for kind in ("Ingress", "Service", "Deployment", "CronJob"):
        drift = deepcopy(objects)
        obj = next(d for d in drift if d["kind"] == kind)
        if kind == "Ingress":
            path_of(obj, 0)["path"] = "/other"
        elif kind == "Service":
            ports = cast("list[Doc]", view(obj["spec"])["ports"])
            ports[0]["port"] = 81
        elif kind == "Deployment":
            ports = cast("list[Doc]", container_of(obj)["ports"])
            ports[0]["containerPort"] = 3001
        else:
            job_template = view(view(obj["spec"])["jobTemplate"])
            job_pod = view(view(job_template["spec"])["template"])
            job_pod["metadata"] = {"labels": {"app": "pr-agent"}}
        with pytest.raises(ValueError, match="PR Agent owner inputs"):
            compile_route(drift, catalog)


def test_redelivery_objects_remain_bound_to_owner_and_not_deleting() -> None:
    objects = owner_render(owner="pr-agent")
    catalog = yaml.safe_load(CATALOG.read_text())
    for kind in ("CronJob", "ConfigMap"):
        for change in (
            {"namespace": "elsewhere"},
            {"deletionTimestamp": "2030-01-01T00:00:00Z"},
        ):
            drift = deepcopy(objects)
            view(next(obj for obj in drift if obj["kind"] == kind)["metadata"]).update(change)
            with pytest.raises(ValueError, match="owner identity"):
                compile_route(drift, catalog)


def test_invalid_identity_is_a_value_error_even_after_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from services.public_entry.routes import pr_agent

    monkeypatch.setattr(pr_agent, "eligible", lambda *_a, **_kw: True)
    for obj in cast("list[Obj]", ({}, {"metadata": None}, {"kind": "ConfigMap", "metadata": []})):
        with pytest.raises(ValueError, match="Malformed PR Agent owner inputs"):
            compile_route([obj], {})
