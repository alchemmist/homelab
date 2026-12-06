"""Offline fence regression tests for the Moscow pair chart renderer."""

import copy
import re
from typing import cast

import pytest

from ci.quality.moscow_pair_render import check, main, render


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered document part to a mapping."""
    return cast("dict[str, object]", value)


def test_real_chart_matrix() -> None:
    """The full reviewed setting matrix passes the offline fence."""
    main()


@pytest.mark.parametrize(
    ("mutation", "denial"),
    [
        ("hostNetwork", "unexpected host network"),
        ("hostPort", "unexpected host port"),
        ("service", "public Service"),
        ("replicas", "legacy fence changed"),
    ],
)
def test_rejects_fence_regression(mutation: str, denial: str) -> None:
    """Each reviewed fence rejects its regression with the pinned reason."""
    docs = render("vpn-transit", ("podRehearsal=true", "legacyPortOwner=parked"))
    docs += render("traefik-moscow", ("rehearsal=true",))
    docs = copy.deepcopy(docs)
    deployment = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and _g(d["metadata"])["name"] == "traefik-moscow"
    )
    spec = _g(deployment["spec"])
    template = cast("dict[str, object]", spec["template"])
    pod = cast("dict[str, object]", template["spec"])
    if mutation == "hostNetwork":
        pod["hostNetwork"] = True
    elif mutation == "hostPort":
        app = _g(cast("list[object]", pod["containers"])[0])
        app["ports"] = [{"hostPort": 443}]
    elif mutation == "service":
        service = next(d for d in docs if d["kind"] == "Service")
        _g(service["spec"])["type"] = "NodePort"
    else:
        first = next(d for d in docs if d["kind"] == "Deployment")
        _g(first["spec"])["replicas"] = 1
    with pytest.raises(ValueError, match=re.escape(denial)):
        check(docs, 0)
