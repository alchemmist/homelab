"""Offline contract for the CRD schema projector; no cluster API or download."""

import json as jsonlib

import pytest

from ci.quality.project_schema import crd_projection, strict


def union_fixture() -> dict[str, object]:
    """One CRD whose schema declares a nullable int-or-string union.

    Traefik's IngressRoute CRDs are the real shape that the projector used to
    reject; this is the smallest offline form of it.
    """
    leaf: dict[str, object] = {
        "anyOf": [{"type": "integer"}, {"type": "string"}],
        "nullable": True,
        "x-kubernetes-int-or-string": True,
    }
    return {
        "apiVersion": "apiextensions.k8s.io/v1",
        "kind": "CustomResourceDefinition",
        "spec": {
            "group": "example.test",
            "names": {"kind": "Union"},
            "versions": [
                {
                    "name": "v1alpha1",
                    "served": True,
                    "schema": {
                        "openAPIV3Schema": {
                            "type": "object",
                            "properties": {
                                "apiVersion": {"type": "string"},
                                "kind": {"type": "string"},
                                "metadata": {"type": "object"},
                                "spec": {
                                    "type": "object",
                                    "properties": {"port": dict(leaf)},
                                },
                            },
                        }
                    },
                }
            ],
        },
    }


def test_strict_projects_union_branches_without_rejecting_them() -> None:
    """`oneOf`/`anyOf`/`allOf` branches are a list, not a mapping."""
    for key in ("anyOf", "oneOf", "allOf"):
        node: dict[str, object] = {key: [{"type": "integer"}, {"type": "string"}]}
        result = strict(jsonlib.loads(jsonlib.dumps(node)))
        assert isinstance(result[key], list)
        assert result[key] == [{"type": "integer"}, {"type": "string"}]


def test_int_or_string_leaf_keeps_its_explicit_type() -> None:
    node: dict[str, object] = {
        "anyOf": [{"type": "integer"}, {"type": "string"}],
        "x-kubernetes-int-or-string": True,
    }
    result = strict(jsonlib.loads(jsonlib.dumps(node)))
    assert result["type"] == ["integer", "string"]
    assert result["x-kubernetes-int-or-string"] is True


def mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def test_crd_projection_accepts_a_nullable_union() -> None:
    """The whole projection path must survive a union nested inside properties."""
    result = crd_projection(union_fixture(), "example.test/v1alpha1", "Union")
    spec = mapping(mapping(result["properties"])["spec"])
    port = mapping(spec["properties"])["port"]
    branches = mapping(port)["anyOf"]
    assert isinstance(branches, list)
    assert {"type": "null"} in branches


def test_strict_still_rejects_a_non_mapping_schema_node() -> None:
    """Narrowing stays strict: a scalar where a schema object is required fails."""
    with pytest.raises(TypeError, match="expected a schema mapping"):
        strict({"properties": {"broken": "not-a-schema"}})
