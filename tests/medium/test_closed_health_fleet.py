"""Guard the Argo-rendered loopback listener boundary."""

from __future__ import annotations

import socket
import subprocess
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_owners import eligible, owner_render

ROOT = Path(__file__).resolve().parents[2]
WIKI_EGRESS_RULE_INDEX = 2
PROBE_TIMEOUT_SECONDS = 6
CLOSED_HEALTH_DEPLOYMENT_COUNT = 3

Doc = dict[str, object]
Docs = list[Doc]
Mutation = Callable[[Doc], object]


def _obj(holder: Doc, key: str) -> Doc:
    return cast("Doc", holder[key])


def _arr(holder: Doc, key: str) -> list[Doc]:
    return cast("list[Doc]", holder[key])


def _meta(doc: Doc) -> Doc:
    return _obj(doc, "metadata")


def _spec(doc: Doc) -> Doc:
    return _obj(doc, "spec")


def _template(doc: Doc) -> Doc:
    return _obj(_spec(doc), "template")


def _pod_spec(doc: Doc) -> Doc:
    return _obj(_template(doc), "spec")


def _container(doc: Doc) -> Doc:
    return _arr(_pod_spec(doc), "containers")[0]


def test_effective_health_fleet() -> None:
    """The full enabled/withdrawn matrix keeps one root policy per entrance.

    Enabled and withdrawn shapes stay exercised even after an
    owner opt-out; verified HTTPS has its own policy/file and
    an independent transition test; the actual owner's release
    is compared, not merely our own duplicate rule.
    """
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/closed-health.yaml").read_text())["spec"]
    chart = ROOT / app["source"]["path"]
    blog, fq, values = app["source"]["helm"]["valueFiles"]
    catalog = yaml.safe_load((chart / values).read_text())
    args = [
        "helm",
        "template",
        "closed-health",
        str(chart),
        "-f",
        str(chart / blog),
        "-f",
        str(chart / fq),
        "-f",
        str(chart / values),
        "--set",
        "closedFormatQuorum=true,closedWiki=true,closedMonori=true,"
        "closedLms=true,closedWishlist=true,closedStatus=true,"
        "closedStatusRedirect=true",
    ]

    def other_objects(raw: bytes) -> Docs:
        return [
            d
            for d in yaml.safe_load_all(raw)
            if d.get("metadata", {}).get("name")
            not in {
                "closed-health-argocd",
                "closed-health-img",
                "closed-health-umami",
                "closed-health-remark42",
                "closed-health-venice-api",
                "closed-health-pr-agent",
            }
        ]

    assert app["destination"]["namespace"] == "public-health-staging"
    (
        policy,
        wiki_policy,
        monori_policy,
        lms_policy,
        wishlist_policy,
        status_policy,
        config,
        *deployments,
    ) = other_objects(subprocess.check_output(args))
    assert policy["kind"] == "NetworkPolicy"
    assert _spec(policy)["ingress"] == []
    peers: list[tuple[Doc, Doc, object]] = []
    assert _spec(wiki_policy)["podSelector"] == _spec(policy)["podSelector"]
    assert _spec(wiki_policy)["policyTypes"] == ["Egress"]
    assert len(_arr(_spec(wiki_policy), "egress")) == 1
    for rule in [
        *_arr(_spec(policy), "egress")[:-1],
        *_arr(_spec(wiki_policy), "egress"),
        _arr(_spec(policy), "egress")[-1],
    ]:
        (peer,) = _arr(rule, "to")
        peers.append(
            (
                _obj(_obj(peer, "namespaceSelector"), "matchLabels"),
                _obj(_obj(peer, "podSelector"), "matchLabels"),
                rule["ports"],
            )
        )
    assert peers == [
        (
            {"kubernetes.io/metadata.name": "schoolbot"},
            {
                "app.kubernetes.io/instance": "schoolbot",
                "app.kubernetes.io/name": "schoolbot",
            },
            [{"port": 8000, "protocol": "TCP"}],
        ),
        (
            {"kubernetes.io/metadata.name": "blog"},
            {"app.kubernetes.io/instance": "blog", "app.kubernetes.io/name": "blog"},
            [{"port": 8080, "protocol": "TCP"}],
        ),
        (
            {"kubernetes.io/metadata.name": "format-quorum"},
            {
                "app.kubernetes.io/instance": "format-quorum",
                "app.kubernetes.io/name": "format-quorum",
            },
            [{"port": 3000, "protocol": "TCP"}],
        ),
        (
            {"kubernetes.io/metadata.name": "wiki"},
            {
                "app.kubernetes.io/name": "hugo-docs-wiki",
                "app.kubernetes.io/instance": "wiki-runtime",
            },
            [{"port": 8080, "protocol": "TCP"}],
        ),
        (
            {"kubernetes.io/metadata.name": "kube-system"},
            {"k8s-app": "kube-dns"},
            [{"port": 53, "protocol": "UDP"}, {"port": 53, "protocol": "TCP"}],
        ),
    ]
    assert config["kind"] == "ConfigMap"
    http = yaml.safe_load(cast("str", _obj(config, "data")["dynamic.yaml"]))["http"]
    assert http["routers"] == {
        **{
            a: {
                "entryPoints": ["closed"],
                "rule": f"Host(`{a}.alchemmist.xyz`) && PathPrefix(`/`)",
                "service": a,
            }
            for a in ("lms", "wishlist")
        },
        **{
            k: {
                "entryPoints": ["closed"],
                "rule": f"Host(`{host}`) && PathPrefix(`/`)",
                "service": "status-policy",
            }
            for k, host in [
                ("status", "status.alchemmist.xyz"),
                ("status-redirect", "kuma.socrat.alchemmist.xyz"),
            ]
        },
        "monori": {
            "entryPoints": ["closed"],
            "rule": "Host(`monori.alchemmist.xyz`) && PathPrefix(`/`)",
            "service": "monori",
        },
        "wiki": {
            "entryPoints": ["closed"],
            "rule": "Host(`wiki.socrat.alchemmist.xyz`) && PathPrefix(`/`)",
            "service": "wiki",
        },
        "format-quorum": {
            "entryPoints": ["closed"],
            "rule": "Host(`fq.alchemmist.xyz`) && PathPrefix(`/`)",
            "service": "format-quorum",
        },
        "www-blog": {
            "entryPoints": ["closed"],
            "rule": "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)",
            "service": "www-blog",
        },
        "health": {
            "entryPoints": ["closed"],
            "rule": "Host(`inform.sch1357.ru`) && Method(`GET`) && Path(`/api/health`)",
            "service": "schoolbot",
        },
    }
    assert http["services"]["schoolbot"]["loadBalancer"]["servers"] == [
        {"url": "http://schoolbot.schoolbot.svc.cluster.local:80"}
    ]
    assert http["services"]["www-blog"]["loadBalancer"]["servers"] == [
        {"url": "http://blog.blog.svc.cluster.local:80"}
    ]
    source = yaml.safe_load((ROOT / "deploy/argocd/apps/blog.yaml").read_text())["spec"]
    chart_path = ROOT / source["source"]["path"]
    helm = source["source"]["helm"]
    assert not helm["parameters"]
    assert source["destination"]["namespace"] == "blog"
    (release_values,) = helm["valueFiles"]
    assert (chart_path / release_values).resolve() == (chart / blog).resolve()
    owner = list(
        other_objects(
            subprocess.check_output(
                [
                    "helm",
                    "template",
                    helm["releaseName"],
                    str(chart_path),
                    "-n",
                    "blog",
                    "-f",
                    str(chart_path / release_values),
                ]
            )
        )
    )
    (ing,) = [d for d in owner if d and d["kind"] == "Ingress"]
    (svc,) = [d for d in owner if d and d["kind"] == "Service"]
    assert _spec(ing)["ingressClassName"] == "traefik"
    assert _obj(_meta(ing), "labels")["homelab.alchemmist.xyz/public-web"] == "true"
    assert set(_obj(_meta(ing), "annotations")) == {"cert-manager.io/cluster-issuer"}
    rules = _arr(_spec(ing), "rules")
    (www,) = [rule for rule in rules if rule["host"] == "www.alchemmist.xyz"]
    assert _obj(www, "http")["paths"] == [
        {
            "path": "/",
            "pathType": "Prefix",
            "backend": {"service": {"name": "blog", "port": {"number": 80}}},
        }
    ]
    assert _meta(svc)["name"] == "blog"
    assert _obj(_spec(svc), "selector") == peers[1][1]
    assert _spec(svc)["ports"] == [{"name": "http", "port": 80, "targetPort": 8080}]
    for overrides in (
        ("--set", "closedBlog=false"),
        ("--set-string", "closedBlog=true"),
        ("--set", "ingress.publicWeb=false"),
        ("--set-string", "ingress.publicWeb=true"),
        ("--set", "ingress.className=private"),
        ("--set-json", 'ingress.hosts=["alchemmist.xyz"]'),
        ("--set", "service.targetPort=9999"),
    ):
        (
            blocked_policy,
            still_wiki,
            still_monori,
            lm,
            wl,
            _st,
            blocked_config,
            *unchanged,
        ) = other_objects(subprocess.check_output([*args, *overrides]))
        assert (lm, wl) == (lms_policy, wishlist_policy)
        assert still_monori == monori_policy
        assert still_wiki == wiki_policy
        assert unchanged == deployments
        assert _arr(_spec(blocked_policy), "egress") == [
            _arr(_spec(policy), "egress")[0],
            *_arr(_spec(policy), "egress")[2:],
        ]
        restricted = yaml.safe_load(cast("str", _obj(blocked_config, "data")["dynamic.yaml"]))[
            "http"
        ]
        assert restricted == {
            "routers": {k: v for k, v in http["routers"].items() if k != "www-blog"},
            "services": {k: v for k, v in http["services"].items() if k != "www-blog"},
        }
    policy_off, separate_wiki, _separate_monori, lm, wl, _st, config_off, *unchanged = (
        other_objects(
            subprocess.check_output(
                [
                    *args[:-2],
                    "--set",
                    "closedWiki=true,closedMonori=true,closedLms=true,"
                    "closedWishlist=true,closedStatus=true,"
                    "closedStatusRedirect=true",
                    "--set-string",
                    "closedFormatQuorum=true",
                ]
            )
        )
    )
    assert (lm, wl) == (lms_policy, wishlist_policy)
    assert unchanged == deployments
    assert _arr(_spec(policy_off), "egress") == [
        rule for i, rule in enumerate(_arr(_spec(policy), "egress")) if i != WIKI_EGRESS_RULE_INDEX
    ]
    after = yaml.safe_load(cast("str", _obj(config_off, "data")["dynamic.yaml"]))["http"]
    for section in ("routers", "services"):
        assert after[section] == {k: v for k, v in http[section].items() if k != "format-quorum"}
    policy_off, separate_wiki, _separate_monori, lm, wl, _st, config_off, *unchanged = (
        other_objects(subprocess.check_output([*args, "--set", "closedWiki=false"]))
    )
    assert (lm, wl) == (lms_policy, wishlist_policy)
    assert unchanged == deployments
    assert policy_off == policy
    assert _spec(separate_wiki) == {**_spec(wiki_policy), "egress": []}
    off = yaml.safe_load(cast("str", _obj(config_off, "data")["dynamic.yaml"]))["http"]
    for section in ("routers", "services"):
        assert off[section] == {k: v for k, v in http[section].items() if k != "wiki"}
    assert _spec(monori_policy) == {
        "podSelector": _spec(policy)["podSelector"],
        "policyTypes": ["Egress"],
        "egress": [
            {
                "to": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "monori"}
                        },
                        "podSelector": {"matchLabels": {"app": "monori"}},
                    }
                ],
                "ports": [{"port": 8000, "protocol": "TCP"}],
            }
        ],
    }
    assert http["services"]["monori"] == {
        "loadBalancer": {"servers": [{"url": "http://monori.monori.svc.cluster.local:80"}]}
    }
    pol, wp, mp, lm, wl, _st, cm, *ds = other_objects(
        subprocess.check_output([*args, "--set", "closedMonori=false"])
    )
    assert (pol, wp, ds) == (policy, wiki_policy, deployments)
    assert _spec(mp) == {
        **_spec(monori_policy),
        "egress": [],
    }
    assert yaml.safe_load(cast("str", _obj(cm, "data")["dynamic.yaml"]))["http"] == {
        section: {k: v for k, v in http[section].items() if k != "monori"}
        for section in ("routers", "services")
    }
    for a, bit, grant in [
        ("lms", "closedLms", lms_policy),
        ("wishlist", "closedWishlist", wishlist_policy),
    ]:
        assert _spec(grant) == {
            "podSelector": _spec(policy)["podSelector"],
            "policyTypes": ["Egress"],
            "egress": [
                {
                    "to": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {"kubernetes.io/metadata.name": a}
                            },
                            "podSelector": {
                                "matchLabels": {
                                    "app.kubernetes.io/name": a,
                                    "app.kubernetes.io/instance": a,
                                }
                            },
                        }
                    ],
                    "ports": [{"port": 8000, "protocol": "TCP"}],
                }
            ],
        }
        assert http["services"][a] == {
            "loadBalancer": {"servers": [{"url": f"http://{a}.{a}.svc.cluster.local:80"}]}
        }
        (
            *policies,
            cm,
        ) = [
            d
            for d in other_objects(subprocess.check_output([*args, "--set", bit + "=false"]))
            if d["kind"] != "Deployment"
        ]
        for off, on in zip(
            policies,
            [
                policy,
                wiki_policy,
                monori_policy,
                lms_policy,
                wishlist_policy,
                status_policy,
            ],
            strict=True,
        ):
            assert off == ({**on, "spec": {**_spec(on), "egress": []}} if on == grant else on)
        assert yaml.safe_load(cast("str", _obj(cm, "data")["dynamic.yaml"]))["http"] == {
            section: {k: v for k, v in http[section].items() if k != a}
            for section in ("routers", "services")
        }
    assert _spec(status_policy) == {
        "podSelector": _spec(policy)["podSelector"],
        "policyTypes": ["Egress"],
        "egress": [
            {
                "to": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "uptime-kuma"}
                        },
                        "podSelector": {"matchLabels": {"app": "public-web-kuma-proxy"}},
                    }
                ],
                "ports": [{"port": 8080, "protocol": "TCP"}],
            }
        ],
    }
    assert http["services"]["status-policy"] == {
        "loadBalancer": {
            "passHostHeader": True,
            "servers": [{"url": "http://public-web-kuma-proxy.uptime-kuma.svc.cluster.local:80"}],
        }
    }
    for status, redirect in [(False, True), (True, False), (False, False)]:
        opts = f"closedStatus={str(status).lower()},closedStatusRedirect={str(redirect).lower()}"
        (
            *policies,
            sp,
            cm,
        ) = [
            d
            for d in other_objects(subprocess.check_output([*args, "--set", opts]))
            if d["kind"] != "Deployment"
        ]
        assert policies == [
            policy,
            wiki_policy,
            monori_policy,
            lms_policy,
            wishlist_policy,
        ]
        assert _spec(sp) == (
            _spec(status_policy) if status or redirect else {**_spec(status_policy), "egress": []}
        )
        after = yaml.safe_load(cast("str", _obj(cm, "data")["dynamic.yaml"]))["http"]
        remove = set()
        if not status:
            remove.add("status")
        if not redirect:
            remove.add("status-redirect")
        assert after["routers"] == {k: v for k, v in http["routers"].items() if k not in remove}
        assert after["services"] == {
            k: v for k, v in http["services"].items() if k != "status-policy" or status or redirect
        }
    placement: dict[object, object] = {}
    for deployment in deployments:
        assert deployment["kind"] == "Deployment"
        template = _template(deployment)
        spec = _pod_spec(deployment)
        assert _obj(_meta(template), "labels")["app"] == "closed-health"
        placement[_obj(_meta(template), "labels")["entrance"]] = _obj(spec, "nodeSelector")[
            "kubernetes.io/hostname"
        ]
        assert not spec.get("hostNetwork")
        assert not spec["automountServiceAccountToken"]
        assert spec["volumes"] == [{"name": "routes", "configMap": {"name": "closed-health"}}]
        (container,) = _arr(spec, "containers")
        assert not container.get("ports")
        container_args = cast("list[str]", container["args"])
        assert [a for a in container_args if a.startswith("--entrypoints")] == [
            "--entrypoints.closed.address=127.0.0.1:8181",
            "--entrypoints.pulse.address=127.0.0.1:8182",
        ]
        assert [a for a in container_args if a.startswith("--providers")] == [
            "--providers.file.directory=/route"
        ]
    assert placement == {k: v["node"] for k, v in catalog["replicas"].items()}


def test_format_quorum_admission_matches_owner_release() -> None:
    """The checked-in root output equals a fresh owner render byte for byte."""
    from ci.quality.closed_root_owners import OUTPUT, render

    assert OUTPUT.read_text() == render()


def test_format_quorum_withdraws_unreviewed_owner_changes() -> None:
    """Any label, route, port, or type drift on the rendered root withdraws it."""
    from ci.quality.closed_root_owners import APP, CATALOG, eligible

    command = [
        "helm",
        "template",
        APP,
        str(ROOT / "charts" / APP),
        "-n",
        APP,
        "-f",
        str(ROOT / "deploy" / APP / "values.yaml"),
        "--set",
        "ingress.publicWeb=true",
    ]
    rows = [r for r in yaml.safe_load_all(subprocess.check_output(command)) if r]
    catalog = yaml.safe_load(CATALOG.read_text())
    assert eligible(rows, catalog)
    drift_checks: list[tuple[str, Mutation]] = [
        ("Ingress", lambda i: _obj(_meta(i), "labels").clear()),
        (
            "Ingress",
            lambda i: _obj(_meta(i), "annotations").update(
                {"traefik.ingress.kubernetes.io/router.middlewares": "auth"}
            ),
        ),
        (
            "Ingress",
            lambda i: _arr(_obj(_arr(_spec(i), "rules")[0], "http"), "paths").clear(),
        ),
        ("Service", lambda s: _spec(s).update({"type": "ExternalName"})),
        ("Service", lambda s: _arr(_spec(s), "ports")[0].update({"targetPort": 80})),
    ]
    for kind, mutate in drift_checks:
        changed = deepcopy(rows)
        mutate(next(r for r in changed if r["kind"] == kind))
        assert not eligible(changed, catalog)
    assert not eligible([*rows, {"kind": "HTTPRoute"}], catalog)


def test_wiki_requires_public_runtime_and_unmodified_named_backend() -> None:
    """The wiki entrance only renders while the public runtime stays unmodified."""
    from ci.quality.closed_root_owners import CATALOG, eligible, owner_render

    rows = owner_render(owner="wiki-runtime")
    catalog = yaml.safe_load(CATALOG.read_text())
    drift_checks: list[tuple[str, Mutation]] = [
        (
            "Deployment",
            lambda r: next(
                x for x in _arr(_container(r), "env") if x["name"] == "WIKI_PUBLIC"
            ).update(value="false"),
        ),
        (
            "Deployment",
            lambda r: _arr(_container(r), "ports")[0].update(containerPort=9999),
        ),
        ("Service", lambda r: _meta(r).update(namespace="private")),
        ("Ingress", lambda r: _obj(_meta(r), "labels").clear()),
        (
            "Ingress",
            lambda r: _obj(_meta(r), "annotations").update(
                {"traefik.ingress.kubernetes.io/router.middlewares": "auth"}
            ),
        ),
    ]
    for kind, change in drift_checks:
        changed = deepcopy(rows)
        change(next(d for d in changed if d["kind"] == kind))
        assert not eligible(changed, catalog, owner="wiki-runtime")
    chart = ROOT / "deploy/wiki-runtime/chart"
    raw = subprocess.check_output(
        [
            "helm",
            "template",
            "wiki-runtime",
            str(chart),
            "-n",
            "wiki",
            "-f",
            str(chart / "../values.yaml"),
            "--set",
            "visibility=private",
        ]
    )
    assert not eligible([r for r in yaml.safe_load_all(raw) if r], catalog, owner="wiki-runtime")


def test_monori_front_only_no_shared_port_authorization() -> None:
    """Monori admission covers only the front workload on its reviewed port."""
    from ci.quality.closed_root_owners import CATALOG, eligible, owner_render

    rows = owner_render(owner="monori")
    catalog = yaml.safe_load(CATALOG.read_text())
    drift_checks: list[tuple[str, str, Mutation]] = [
        (
            "Deployment",
            "monori-back",
            lambda d: _obj(_meta(_template(d)), "labels").update(app="monori"),
        ),
        (
            "Service",
            "monori",
            lambda d: _obj(_spec(d), "selector").update(app="monori-back"),
        ),
        (
            "Ingress",
            "monori",
            lambda d: _obj(
                _obj(_arr(_obj(_arr(_spec(d), "rules")[0], "http"), "paths")[0], "backend"),
                "service",
            ).update(name="monori-sync"),
        ),
        (
            "Deployment",
            "monori",
            lambda d: _arr(_container(d), "ports")[0].update(containerPort=8010),
        ),
        ("Ingress", "monori", lambda d: _meta(d).pop("labels", None)),
    ]
    for kind, name, change in drift_checks:
        changed = deepcopy(rows)
        change(next(d for d in changed if d["kind"] == kind and _meta(d)["name"] == name))
        assert not eligible(changed, catalog, owner="monori")


def test_lms_and_wishlist_reject_side_channels_and_unselected_routes() -> None:
    """LMS and wishlist reject side channels and unselected routes."""
    from ci.quality.closed_root_owners import CATALOG, eligible, owner_render

    catalog = yaml.safe_load(CATALOG.read_text())
    for app in ("lms", "wishlist"):
        rows = owner_render(owner=app)
        drift_checks: list[tuple[str, Mutation]] = [
            (
                "Ingress",
                lambda d: _obj(_meta(d), "labels").pop("homelab.alchemmist.xyz/public-web", None),
            ),
            (
                "Ingress",
                lambda d: _obj(_meta(d), "annotations").update(
                    {"traefik.ingress.kubernetes.io/router.middlewares": "oidc"}
                ),
            ),
            (
                "Service",
                lambda d: _arr(_spec(d), "ports")[0].update(targetPort="metrics"),
            ),
            (
                "Service",
                lambda d: _obj(_spec(d), "selector").update(
                    {"app.kubernetes.io/name": "wishlist-image-optimizer"}
                ),
            ),
            (
                "Deployment",
                lambda d: _arr(_container(d), "ports")[0].update(containerPort=8001),
            ),
        ]
        for kind, mutate in drift_checks:
            changed = deepcopy(rows)
            mutate(next(d for d in changed if d["kind"] == kind and _meta(d)["name"] == app))
            assert not eligible(changed, catalog, owner=app)


def test_argo_uses_only_the_verified_https_upstream_or_withdraws_completely() -> None:
    """Argo only reaches its verified HTTPS upstream, else the route withdraws."""
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/closed-health.yaml").read_text())["spec"]
    src = app["source"]
    chart = ROOT / src["path"]
    args = [
        "helm",
        "template",
        "closed-health",
        str(chart),
        "-n",
        app["destination"]["namespace"],
    ]
    for f in src["helm"]["valueFiles"]:
        args += ["-f", str(chart / f)]

    def render(flag: str, value: str) -> dict[tuple[str, str], Doc]:
        return {
            (o["kind"], o["metadata"]["name"]): o
            for o in yaml.safe_load_all(
                subprocess.check_output([*args, flag, "closedArgo=" + value])
            )
            if o
        }

    active = render("--set", "true")
    policy = _obj(active["NetworkPolicy", "closed-health-argocd"], "spec")
    assert policy["egress"] == [
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "argocd"}},
                    "podSelector": {
                        "matchLabels": {
                            "app.kubernetes.io/name": "argocd-server",
                            "app.kubernetes.io/instance": "argo-cd",
                        }
                    },
                }
            ],
            "ports": [{"port": 8080, "protocol": "TCP"}],
        }
    ]
    assert policy["policyTypes"] == ["Egress"]
    assert policy["podSelector"] == {"matchLabels": {"app": "closed-health"}}
    content = yaml.safe_load(
        cast("str", _obj(active["ConfigMap", "closed-health"], "data").pop("argocd.yaml"))
    )
    assert content == {
        "http": {
            "routers": {
                "argocd": {
                    "entryPoints": ["closed"],
                    "rule": "Host(`argocd.socrat.alchemmist.xyz`) && PathPrefix(`/`)",
                    "service": "argocd",
                }
            },
            "services": {
                "argocd": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "serversTransport": "argocd-verified-tls",
                        "servers": [
                            {"url": "https://argo-cd-argocd-server.argocd.svc.cluster.local:443"}
                        ],
                    }
                }
            },
            "serversTransports": {
                "argocd-verified-tls": {
                    "serverName": "argocd.socrat.alchemmist.xyz",
                    "insecureSkipVerify": False,
                }
            },
        }
    }
    policy["egress"] = []
    assert active == render("--set", "false") == render("--set-string", "true")


def test_img_only_reaches_the_reviewed_nginx_listener() -> None:
    """The img entrance only reaches its reviewed nginx listener."""
    catalog = yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())
    docs = owner_render(owner="img-proxy")

    def admit(rows: Docs) -> bool:
        return bool(eligible(rows, catalog, owner="img-proxy"))

    assert admit(docs)
    for kind, name in [
        ("Deployment", "img-proxy"),
        ("ConfigMap", "img-proxy-nginx"),
        ("ConfigMap", "img-proxy-service-vpn"),
    ]:
        rows = deepcopy(docs)
        mutated = next(d for d in rows if (d["kind"], _meta(d)["name"]) == (kind, name))
        _meta(mutated)["labels"] = {"changed": "true"}
        assert not admit(rows)
    assert not admit([*docs, deepcopy(docs[-1])])
    args = [
        "helm",
        "template",
        "closed-health",
        str(ROOT / "deploy/public-web/closed-health"),
        "-n",
        "public-health-staging",
        "-f",
        str(ROOT / "deploy/public-web/entrances.yaml"),
    ]

    def render(flag: str, val: str) -> dict[tuple[str, str], Doc]:
        return {
            (d["kind"], d["metadata"]["name"]): d
            for d in yaml.safe_load_all(subprocess.check_output([*args, flag, "closedImg=" + val]))
            if d
        }

    active = render("--set", "true")
    pol = _obj(active["NetworkPolicy", "closed-health-img"], "spec")
    assert pol["egress"] == [
        {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "img-proxy"}
                    },
                    "podSelector": {
                        "matchLabels": {
                            "app.kubernetes.io/name": "img-proxy",
                            "app.kubernetes.io/instance": "img-proxy",
                        }
                    },
                }
            ],
            "ports": [{"port": 8080, "protocol": "TCP"}],
        }
    ]
    dynamic = yaml.safe_load(
        cast("str", _obj(active["ConfigMap", "closed-health"], "data").pop("img.yaml"))
    )["http"]
    assert dynamic["routers"] == {
        "img": {
            "entryPoints": ["closed"],
            "rule": "Host(`img.alchemmist.xyz`) && PathPrefix(`/`)",
            "service": "img",
        }
    }
    assert dynamic["services"] == {
        "img": {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [{"url": "http://img-proxy.img-proxy.svc.cluster.local:80"}],
            }
        }
    }
    pol["egress"] = []
    assert active == render("--set", "false") == render("--set-string", "true")


@pytest.mark.parametrize(
    ("app", "bit", "port"),
    [
        ("umami", "closedUmami", 3000),
        ("remark42", "closedRemark", 8080),
        ("venice-api", "closedVenice", 8080),
        ("pr-agent", "closedPrAgent", 3000),
    ],
)
def test_selected_app_only_reaches_its_reviewed_http_listener(
    app: str, bit: str, port: int
) -> None:
    """Each optional app only reaches its reviewed HTTP listener."""
    catalog = yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())
    docs = owner_render(owner=app)

    def admit(rows: Docs) -> bool:
        return bool(eligible(rows, catalog, owner=app))

    assert admit(docs)
    venice = app == "venice-api"
    peer = "venice-browser-candidate" if venice else app
    host = (
        "venice.socrat.alchemmist.xyz"
        if venice
        else "pr-agent.socrat.alchemmist.xyz"
        if app == "pr-agent"
        else f"{app}.alchemmist.xyz"
    )
    rows = deepcopy(docs)
    deployment = next(d for d in rows if d["kind"] == "Deployment" and _meta(d)["name"] == peer)
    container = next(
        c
        for c in _arr(_pod_spec(deployment), "containers")
        if c["name"] == ("bridge" if venice else app)
    )
    _arr(container, "ports")[0]["containerPort"] = 3001
    assert not admit(rows)
    assert not admit([*docs, deepcopy(docs[-1])])
    args = [
        "helm",
        "template",
        "closed-health",
        str(ROOT / "deploy/public-web/closed-health"),
        "-n",
        "public-health-staging",
        "-f",
        str(ROOT / "deploy/public-web/entrances.yaml"),
    ]

    def render(flag: str, val: str) -> dict[tuple[str, str], Doc]:
        return {
            (d["kind"], d["metadata"]["name"]): d
            for d in yaml.safe_load_all(subprocess.check_output([*args, flag, bit + "=" + val]))
            if d
        }

    active = render("--set", "true")
    pol = _obj(active["NetworkPolicy", f"closed-health-{app}"], "spec")
    assert pol["egress"] == [
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": app}},
                    "podSelector": {
                        "matchLabels": {
                            "app": peer,
                        }
                    },
                }
            ],
            "ports": [{"port": port, "protocol": "TCP"}],
        }
    ]
    dynamic = yaml.safe_load(
        cast("str", _obj(active["ConfigMap", "closed-health"], "data").pop(f"{app}.yaml"))
    )["http"]
    assert dynamic["routers"] == {
        app: {
            "entryPoints": ["closed"],
            "rule": f"Host(`{host}`) && PathPrefix(`/`)",
            "service": app,
        }
    }
    assert dynamic["services"] == {
        app: {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [
                    {"url": f"http://{app}.{app}.svc.cluster.local:{8080 if venice else 80}"}
                ],
            }
        }
    }
    pol["egress"] = []
    assert active == render("--set", "false") == render("--set-string", "true")


def test_schoolbot_sample_requires_complete_json_http_response() -> None:
    """Only a complete JSON HTTP exchange classifies as healthy."""
    from ci.quality.closed_schoolbot_samples import classify

    raw = (
        b"HTTP/1.0 200 OK\r\n"
        b"Content-Type: application/json\r\n"
        b"Content-Length: 11\r\n"
        b"\r\n"
        b'{"ok":true}'
    )
    assert classify(raw) == "healthy"
    for bad in (
        b"",
        raw[:-1],
        raw.replace(b"200 OK", b"504 Gateway Timeout"),
        raw.replace(b"application/json", b"text/html"),
        raw.replace(b"true", b"null"),
        b"x" * 8193,
    ):
        assert classify(bad) != "healthy"


@pytest.mark.parametrize(
    ("mode", "query"),
    [
        ("named", "schoolbot.schoolbot.svc.cluster.local"),
        ("absolute", "schoolbot.schoolbot.svc.cluster.local."),
        ("numeric", None),
        ("listener", None),
    ],
)
def test_schoolbot_phases_report_only_fixed_target_timing(
    monkeypatch: pytest.MonkeyPatch, mode: str, query: str | None
) -> None:
    """The probe only reports fixed-target phase timings for its allowlist."""
    import io

    from ci.quality import schoolbot_phase_probe as probe

    vip = "10.43.0.1"
    expected = ("127.0.0.1", 8181) if mode == "listener" else (vip, 80)
    lookups = []

    def resolve(name: str, *_args: object) -> list[tuple[None, None, None, None, tuple[str, int]]]:
        lookups.append(name)
        return [(None, None, None, None, (vip, 80))]

    class Sock:
        """Stand-in for the fixed probe socket with a canned healthy reply."""

        HEALTH = (
            b"HTTP/1.0 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 11\r\n"
            b"\r\n"
            b'{"ok":true}'
        )

        def __enter__(self) -> Sock:

            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def settimeout(self, timeout: float) -> None:
            assert timeout == PROBE_TIMEOUT_SECONDS

        def connect(self, address: tuple[str, int]) -> None:
            assert address == expected

        def sendall(self, data: bytes) -> None:
            assert data == (
                b"GET /api/health HTTP/1.0\r\nHost: inform.sch1357.ru\r\nConnection: close\r\n\r\n"
            )

        def makefile(self, *_args: object) -> io.BytesIO:
            return io.BytesIO(self.HEALTH)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "socket", lambda *_args: Sock())
    r = probe.sample(mode, vip)
    assert r.pop("outcome") == "healthy"
    assert lookups == ([query] if query else [])
    assert set(r) == {"tcp_ms", "headers_ms", "body_ms"} | ({"dns_ms"} if query else set())
    assert all(cast("float", v) >= 0 for v in r.values())
    if query:
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_args: [])
        assert probe.sample(mode, vip)["outcome"] == "unexpected-dns"
    with pytest.raises(ValueError, match="unexpected probe destination"):
        probe.sample(mode, "127.0.0.1")


@pytest.mark.parametrize(
    "drift",
    [
        "narrow",
        "middleware",
        "alias",
        "no-opt-in",
        "selector",
        "port",
        "second-container",
        "second-workload",
    ],
)
def test_blog_render_drift_withholds_www(drift: str) -> None:
    """Any blog render drift withdraws the www entrance entirely."""
    catalog = yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())
    docs = owner_render(owner="blog")
    assert eligible(docs, catalog, owner="blog")
    ing = next(d for d in docs if d["kind"] == "Ingress")
    svc = next(d for d in docs if d["kind"] == "Service")
    dep = next(d for d in docs if d["kind"] == "Deployment")
    containers = _arr(_pod_spec(dep), "containers")
    rules = _arr(_spec(ing), "rules")
    if drift == "narrow":
        _arr(_obj(rules[1], "http"), "paths")[0]["path"] = "/articles"
    elif drift == "middleware":
        _obj(_meta(ing), "annotations")["traefik.ingress.kubernetes.io/router.middlewares"] = (
            "blog-login"
        )
    elif drift == "alias":
        rules[0]["host"] = "other.alchemmist.xyz"
    elif drift == "no-opt-in":
        _obj(_meta(ing), "labels").clear()
    elif drift == "selector":
        _obj(_spec(svc), "selector").pop("app.kubernetes.io/instance")
    elif drift == "port":
        _arr(containers[0], "ports")[0]["containerPort"] = 9000
    elif drift == "second-container":
        containers.append(cast("Doc", {"name": "sidecar"}))
    else:
        docs.append(deepcopy(dep))
    assert not eligible(docs, catalog, owner="blog")


def test_tcp_resolver_changes_only_closed_pod_resolver_options() -> None:
    """The TCP resolver toggle only adds the closed-pod resolver option."""
    chart = ROOT / "deploy/public-web/closed-health"
    args = [
        "helm",
        "template",
        "closed-health",
        str(chart),
        "-n",
        "public-health-staging",
    ]
    for f in (
        "deploy/blog/values.yaml",
        "deploy/public-web/closed-root-owners.yaml",
        "deploy/public-web/entrances.yaml",
    ):
        args += ["-f", str(ROOT / f)]

    def render(*opts: str) -> Docs:
        return [d for d in yaml.safe_load_all(subprocess.check_output([*args, *opts])) if d]

    default = render()
    assert default == render("--set", "useTcpResolver=false")
    candidate = render("--set", "useTcpResolver=true")
    deploys = [d for d in candidate if d["kind"] == "Deployment"]
    assert len(deploys) == CLOSED_HEALTH_DEPLOYMENT_COUNT
    for deploy in deploys:
        assert _pod_spec(deploy).pop("dnsConfig") == {"options": [{"name": "use-vc"}]}
    assert candidate == default
    bad = subprocess.run(
        [*args, "--set-string", "useTcpResolver=true"],
        capture_output=True,
        check=False,
    )
    assert bad.returncode
    assert b"useTcpResolver must be a boolean" in bad.stderr


def test_pr_agent_never_admits_the_redelivery_job_as_a_backend() -> None:
    """A labeled redelivery CronJob never becomes an admitted backend."""
    docs = owner_render(owner="pr-agent")
    catalog = yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())
    job = next(d for d in docs if d["kind"] == "CronJob")
    template = _obj(_obj(_obj(_spec(job), "jobTemplate"), "spec"), "template")
    cast("Doc", template.setdefault("metadata", {}))["labels"] = {"app": "pr-agent"}
    assert not eligible(docs, catalog, owner="pr-agent")
