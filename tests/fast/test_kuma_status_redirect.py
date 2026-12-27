"""Source contracts for the read-only Gatus proxy that preserves legacy Kuma URLs."""

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

import pytest

from tests.support.public_entry_contract import assert_read_only_status_policy, render

KUMA_PROXY = "public-web-kuma-proxy"
SPREAD_REPLICAS = 2
MIN_READY_SECONDS = 5
THREE_SITE_REPLICAS = 3


@pytest.fixture(scope="module")
def rendered_policy() -> str:
    """Inspect the ConfigMap actually emitted by the owner chart, without a cluster."""
    [config] = [d for d in render("uptime-kuma") if d["kind"] == "ConfigMap"]
    data = cast("dict[str, object]", config["data"])
    return cast("str", data["nginx.conf"])


def test_public_read_only_status_and_legacy_https_redirect(
    rendered_policy: str,
) -> None:
    """The only proxy pass is inside the allowlist; socket, push and admin paths default to 404."""
    assert_read_only_status_policy(rendered_policy)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "upstream kuma {",
            "upstream kuma { server dummy.invalid:80; }\nupstream unused {",
        ),
        ("gatus.uptime-kuma.svc.cluster.local:80", "dummy.invalid:80"),
        ("^(GET|HEAD)$", "^(GET|HEAD|POST)$"),
        ("endpoints/|suites/|favicon", "socket.io|endpoints/|suites/|favicon"),
        ("return 302 /;", "return 302 http://gatus:8080/;"),
        ("location / { return 404; }", "location / { proxy_pass http://kuma; }"),
    ],
)
def test_proxy_rejects_unsafe_mutations(rendered_policy: str, old: str, new: str) -> None:
    """Mutate the real policy only after passing the positive control."""
    assert_read_only_status_policy(rendered_policy)
    assert old in rendered_policy
    with pytest.raises(AssertionError):
        assert_read_only_status_policy(rendered_policy.replace(old, new))


def test_exact_status_owner_label_preserves_readonly_proxy_and_legacy_redirect() -> None:
    import subprocess

    import yaml

    from tests.support.public_entry_contract import ROOT

    app = yaml.safe_load((ROOT / "deploy/argocd/apps/uptime-kuma.yaml").read_text())["spec"]
    src = app["source"]
    helm = src["helm"]
    base = [
        "helm",
        "template",
        helm["releaseName"],
        str(ROOT / src["path"]),
        "-n",
        app["destination"]["namespace"],
    ]

    def parameters(*, omit: object = ()) -> list[str]:
        options: list[str] = []
        excluded = frozenset(omit) if isinstance(omit, (set, frozenset)) else ()
        for p in helm["parameters"]:
            if p["name"] in excluded:
                continue
            flag = "--set-string" if p.get("forceString", False) else "--set"
            options.extend([flag, p["name"] + "=" + p["value"]])
        return options

    options = parameters()

    def docs(args: list[str]) -> list[dict[str, object]]:
        rendered = list(yaml.safe_load_all(subprocess.check_output(base + args, text=True)))
        return [d for d in rendered if d]

    def reader(objects: list[dict[str, object]]) -> dict[str, object]:
        candidates = [
            d
            for d in objects
            if d
            and d.get("kind") == "Ingress"
            and _child(d, "metadata").get("name") == "uptime-kuma"
        ]
        (obj,) = candidates
        return obj

    key = "homelab.alchemmist.xyz/public-web"
    expected = docs(parameters(omit={"publicStatusHost"}))
    meta = _child(reader(expected), "metadata")
    labels = cast("dict[str, object]", meta.setdefault("labels", {}))
    assert key not in labels
    labels[key] = "true"
    current = docs(options)
    assert expected == current
    (rule,) = _kids(_child(reader(current), "spec"), "rules")
    assert rule["host"] == "status.alchemmist.xyz"
    (route,) = _kids(_child(rule, "http"), "paths")
    assert _child(_child(route, "backend"), "service") == {
        "name": "public-web-kuma-proxy",
        "port": {"number": 80},
    }
    retained = [p for p in helm["parameters"] if p["name"] != "host"]
    assert [p["value"] for p in retained if p["name"] == "publicStatusHost"] == [rule["host"]]
    mismatched = parameters(omit={"host"})
    changed = reader(docs([*mismatched, "--set-string", "host=other.invalid"]))
    assert _kids(_child(changed, "spec"), "rules")[0]["host"] == "other.invalid"
    stale_labels = cast("dict[str, object]", _child(changed, "metadata").get("labels", {}))
    assert key not in stale_labels
    invalid = subprocess.run(
        [*base, *options, "--set", "publicEntry.kumaPolicyProxy.enabled=false"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert invalid.returncode
    assert "read-only policy proxy" in invalid.stderr


def test_closed_status_requires_reviewed_policy_and_keeps_host_decisions_independent() -> None:
    from copy import deepcopy

    import yaml

    from ci.quality.closed_status_owner import NS, PROXY, admission, owner_objects
    from ci.quality.public_web import CATALOG

    docs = owner_objects()
    catalog = yaml.safe_load(CATALOG.read_text())
    yes = {"closedStatus": True, "closedStatusRedirect": True}
    no = dict.fromkeys(yes, False)
    assert admission(docs, catalog) == yes
    mutations: list[tuple[str, str, Callable[[dict[str, object]], None]]] = [
        ("ConfigMap", "public-web-kuma-policy", _wipe_policy_config),
        ("Deployment", PROXY, _wipe_proxy_volumes),
        ("Service", PROXY, _repoint_proxy_selector),
        ("Deployment", "gatus", _mislabel_gatus),
    ]
    for kind, name, change in mutations:
        clone: list[dict[str, object]] = deepcopy(docs)
        change(
            next(d for d in clone if d["kind"] == kind and _child(d, "metadata")["name"] == name)
        )
        assert admission(clone, catalog) == no
    for host, key in [
        (NS, "closedStatus"),
        ("kuma-admin-browser", "closedStatusRedirect"),
    ]:
        clone_ing: list[dict[str, object]] = deepcopy(docs)
        ing = next(
            d for d in clone_ing if d["kind"] == "Ingress" and _child(d, "metadata")["name"] == host
        )
        _child(_child(ing, "metadata"), "labels").clear()
        assert admission(clone_ing, catalog) == {**yes, key: False}
        _kids(_child(ing, "spec"), "rules")[0]["host"] = "*.alchemmist.xyz"
        assert admission(clone_ing, catalog) == no


def _child(holder: dict[str, object], key: str) -> dict[str, object]:
    return cast("dict[str, object]", holder[key])


def _kids(holder: dict[str, object], key: str) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", holder[key])


def _wipe_policy_config(doc: dict[str, object]) -> None:
    cast("dict[str, object]", doc["data"]).clear()


def _wipe_proxy_volumes(doc: dict[str, object]) -> None:
    volumes = _pod_spec(doc)["volumes"]
    cast("list[object]", volumes).clear()


def _repoint_proxy_selector(doc: dict[str, object]) -> None:
    _child(_child(doc, "spec"), "selector").update(app="gatus")


def _mislabel_gatus(doc: dict[str, object]) -> None:
    _child(_child(_doc_template(doc), "metadata"), "labels").update(app=KUMA_PROXY)


def _doc_template(doc: dict[str, object]) -> dict[str, object]:
    return _child(_child(doc, "spec"), "template")


def _pod_spec(doc: dict[str, object]) -> dict[str, object]:
    return _child(_doc_template(doc), "spec")


def _indexed(
    rows: list[dict[str, object]],
) -> dict[tuple[str, str], dict[str, object]]:
    return {
        (cast("str", r["kind"]), cast("str", _child(r, "metadata")["name"])): r for r in rows if r
    }


def _spread_args() -> list[str]:
    from ci.quality.closed_status_owner import NS
    from ci.quality.public_web import ROOT

    return [
        "helm",
        "template",
        NS,
        str(ROOT / "charts/uptime-kuma"),
        "-n",
        NS,
        "--set",
        "publicStatusHost=status.alchemmist.xyz",
    ]


def test_spread_changes_only_proxy_placement_not_gatus_or_any_route() -> None:
    import subprocess

    import yaml

    from ci.quality.closed_status_owner import PROXY, SPREAD, owner_objects

    selected = _indexed(owner_objects())
    args = _spread_args()
    fallback_render = list(yaml.safe_load_all(subprocess.check_output(args)))
    fallback = _indexed([d for d in fallback_render if d])
    new = _child(selected[("Deployment", PROXY)], "spec")
    old = _child(fallback[("Deployment", PROXY)], "spec")
    assert new["replicas"] == SPREAD_REPLICAS
    assert old["replicas"] == 1
    new["replicas"] = 1
    min_ready = new.pop("minReadySeconds")
    strategy = new.pop("strategy")
    assert min_ready == MIN_READY_SECONDS
    assert strategy == {
        "type": "RollingUpdate",
        "rollingUpdate": {"maxUnavailable": 1, "maxSurge": 1},
    }
    pod = _child(_child(new, "template"), "spec")
    labels = _child(_child(_child(new, "template"), "metadata"), "labels")
    spread = "homelab.alchemmist.xyz/status-proxy-replica"
    assert labels.pop(spread) == "spread"
    assert pod.pop("affinity") == {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [
                    {
                        "matchExpressions": [
                            {
                                "key": "kubernetes.io/hostname",
                                "operator": "In",
                                "values": ["socrat-0", "socrat-2"],
                            }
                        ]
                    }
                ]
            }
        },
        "podAntiAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": [
                {
                    "topologyKey": "kubernetes.io/hostname",
                    "labelSelector": {"matchLabels": {spread: "spread"}},
                }
            ]
        },
    }
    assert "nodeSelector" not in pod
    pod["nodeSelector"] = {"kubernetes.io/hostname": "socrat-0"}
    assert selected == fallback
    invalid = subprocess.run(
        [*args, "--set-string", SPREAD + "=false"], capture_output=True, check=False
    )
    assert invalid.returncode
    assert b"must be boolean" in invalid.stderr


def test_optional_three_site_spread_changes_only_three_placement_fields() -> None:
    import subprocess

    import yaml

    from ci.quality.closed_root_owners import CATALOG
    from ci.quality.closed_status_owner import PROXY, SPREAD, admission, owner_objects

    flag = "publicEntry.kumaPolicyProxy.includeMoscowInSpread"
    args = _spread_args()
    baseline = _indexed(owner_objects())

    def render(*flags: str) -> dict[tuple[str, str], dict[str, object]]:
        rendered = list(yaml.safe_load_all(subprocess.check_output([*args, *flags])))
        return _indexed([d for d in rendered if d])

    spread = ["--set", SPREAD + "=true"]
    assert render(*spread, "--set", flag + "=false") == baseline
    three = render(*spread, "--set", flag + "=true")
    catalog = yaml.safe_load(CATALOG.read_text())
    accepted = {"closedStatus": True, "closedStatusRedirect": True}
    assert admission(list(baseline.values()), catalog) == accepted
    assert admission(list(three.values()), catalog) == dict.fromkeys(accepted, False)
    spec = _child(three[("Deployment", PROXY)], "spec")
    assert spec["replicas"] == THREE_SITE_REPLICAS
    spec["replicas"] = 2
    pod = _child(_child(spec, "template"), "spec")
    assert "nodeSelector" not in pod
    assert pod.pop("tolerations") == [
        {
            "key": "homelab.io/bootstrap",
            "operator": "Equal",
            "value": "true",
            "effect": "NoSchedule",
        }
    ]
    affinity_root = _child(pod, "affinity")
    node_affinity = _child(affinity_root, "nodeAffinity")
    required = _child(node_affinity, "requiredDuringSchedulingIgnoredDuringExecution")
    selector_terms = _kids(required, "nodeSelectorTerms")
    expressions = _kids(selector_terms[0], "matchExpressions")
    nodes = cast("list[str]", expressions[0]["values"])
    assert nodes == ["socrat-0", "socrat-2", "socrat-4"]
    nodes.pop()
    assert three == baseline
    for opts, reason in [
        (["--set", flag + "=true"], b"requires spread"),
        ([*spread, "--set-string", flag + "=false"], b"must be boolean"),
    ]:
        result = subprocess.run([*args, *opts], capture_output=True, check=False)
        assert result.returncode
        assert reason in result.stderr
