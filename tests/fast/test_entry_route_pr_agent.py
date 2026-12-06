"""Offline owner-render evidence for the PR Agent file adapter."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.pr_agent import compile_route


def test_owner_render_and_drift() -> None:
    objects = owner_render(owner="pr-agent")
    catalog = yaml.safe_load(CATALOG.read_text())
    fragment = compile_route(objects, catalog)
    router = fragment["http"]["routers"]["pr_agent-root"]
    assert router["tls"] == {}
    assert router["entryPoints"] == ["websecure"]
    assert router["rule"] == "Host(`pr-agent.socrat.alchemmist.xyz`) && PathPrefix(`/`)"
    assert router["priority"] == len(router["rule"].encode())
    assert router["service"] == "pr_agent-native"
    assert fragment["http"]["services"][router["service"]] == {
        "loadBalancer": {
            "passHostHeader": True,
            "servers": [{"url": "http://pr-agent.pr-agent.svc.cluster.local:80"}],
        }
    }
    with pytest.raises(ValueError, match="PR Agent owner inputs"):
        compile_route(objects, {})
    for kind in ("Ingress", "Service", "Deployment", "CronJob"):
        drift = deepcopy(objects)
        obj = next(d for d in drift if d["kind"] == kind)
        if kind == "Ingress":
            obj["spec"]["rules"][0]["http"]["paths"][0]["path"] = "/other"
        elif kind == "Service":
            obj["spec"]["ports"][0]["port"] = 81
        elif kind == "Deployment":
            obj["spec"]["template"]["spec"]["containers"][0]["ports"][0]["containerPort"] = 3001
        else:
            obj["spec"]["jobTemplate"]["spec"]["template"]["metadata"] = {
                "labels": {"app": "pr-agent"}
            }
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
            next(obj for obj in drift if obj["kind"] == kind)["metadata"].update(change)
            with pytest.raises(ValueError, match="owner identity"):
                compile_route(drift, catalog)


def test_invalid_identity_is_a_value_error_even_after_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from services.public_entry.routes import pr_agent

    monkeypatch.setattr(pr_agent, "eligible", lambda *_a, **_kw: True)
    for obj in ({}, {"metadata": None}, {"kind": "ConfigMap", "metadata": []}):
        with pytest.raises(ValueError, match="Malformed PR Agent owner inputs"):
            compile_route([obj], {})
