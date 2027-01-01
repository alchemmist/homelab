"""Test exact TLS ownership independently of controller placement and selected probe sites.

The reviewed fixtures are heterogeneous YAML mappings; the narrow
literal shapes are asserted in the tests themselves, so the
containers stay object maps and each nested hop goes through the
narrowing helpers in this module.
"""

import copy
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import cast

import pytest

from ci.quality.charts import argocd_targets, render
from ci.quality.public_tls_sources import inventory

CAT: dict[str, object] = {
    "hosts": {
        "site": {"app.test": {"dns": "managed"}},
        "files": {"app.test": {"dns": "managed"}},
        "transit": {"vpn.test": {"route": "vpn-transit"}},
    }
}
ING: dict[str, object] = {
    "kind": "Ingress",
    "metadata": {"namespace": "site"},
    "spec": {
        "ingressClassName": "traefik",
        "rules": [{"host": "app.test"}],
        "tls": [{"hosts": ["app.test"], "secretName": "site-tls"}],
    },
}
PATH: dict[str, object] = {
    "kind": "Ingress",
    "metadata": {"namespace": "files"},
    "spec": {"ingressClassName": "traefik", "rules": [{"host": "app.test"}]},
}
CERT: dict[str, object] = {
    "kind": "Certificate",
    "metadata": {"namespace": "site", "generation": 1},
    "spec": {"secretName": "site-tls", "dnsNames": ["app.test"]},
    "status": {
        "conditions": [{"type": "Ready", "status": "True", "observedGeneration": 1}]
    },
}


def _map(value: object) -> dict[str, object]:
    """Narrow one reviewed nested YAML mapping."""
    return cast("dict[str, object]", value)


def _messages(value: object) -> list[str]:
    """Narrow the reviewed inventory error list."""
    return cast("list[str]", value)


def _objects(value: object) -> list[object]:
    """Narrow one reviewed list of nested YAML entries."""
    return cast("list[object]", value)


def _names(value: object) -> list[str]:
    """Narrow one reviewed list of DNS names."""
    return cast("list[str]", value)


def test_shared_path_owner_does_not_grant_secret_access() -> None:
    report = inventory(CAT, [ING, PATH, CERT])
    assert report["errors"] == []
    assert report["hostSources"] == {"app.test": "site/site-tls"}
    assert report["namedGetRules"] == {
        "site": {
            "apiGroups": [""],
            "verbs": ["get"],
            "resources": ["secrets"],
            "resourceNames": ["site-tls"],
        }
    }


@pytest.mark.parametrize(
    "case",
    [
        "competing-source",
        "duplicate-writer",
        "unready",
        "no-dns-name",
        "missing-owner",
        "wrong-class",
    ],
)
def test_invalid_inventory_emits_no_candidate_rules(case: str) -> None:
    items = copy.deepcopy([ING, PATH, CERT])
    if case == "competing-source":
        _map(_map(items[1])["spec"])["tls"] = _map(ING["spec"])["tls"]
    elif case == "duplicate-writer":
        items.append(CERT)
    elif case == "unready":
        del _map(items[2])["status"]
    elif case == "no-dns-name":
        _map(_map(items[2])["spec"])["dnsNames"] = ["another.test"]
    elif case == "missing-owner":
        items.pop(1)
    else:
        _map(_map(items[0])["spec"])["ingressClassName"] = "other"
    report = inventory(CAT, items)
    assert report["errors"]
    assert not report["namedGetRules"]


def test_two_ingresses_can_share_one_multiname_certificate() -> None:
    catalog = copy.deepcopy(CAT)
    _map(_map(catalog["hosts"])["site"])["alias.test"] = {"dns": "managed"}
    owner, cert = copy.deepcopy([ING, CERT])
    owner_tls = _objects(_map(owner["spec"])["tls"])
    _names(_map(owner_tls[0])["hosts"]).append("alias.test")
    _names(_map(cert["spec"])["dnsNames"]).append("alias.test")
    alias: dict[str, object] = {
        "kind": "Ingress",
        "metadata": {"namespace": "site"},
        "spec": {"ingressClassName": "traefik", "rules": [{"host": "alias.test"}]},
    }
    report = inventory(catalog, [owner, cert, PATH, alias])
    assert not report["errors"]
    assert _map(report["hostSources"])["alias.test"] == "site/site-tls"
    _names(_map(cert["spec"])["dnsNames"]).append("private.test")
    assert not inventory(catalog, [owner, cert, PATH, alias])["namedGetRules"]


def test_mixed_route_reports_conflict_and_withholds_rules() -> None:
    mixed = copy.deepcopy(ING)
    _map(mixed["metadata"])["name"] = "mixed"
    _objects(_map(mixed["spec"])["rules"]).append({"host": "unknown.test"})
    report = inventory(CAT, [mixed, PATH, CERT])
    errors = _messages(report["errors"])
    assert "site/mixed: mixed ordinary and undeclared hosts" in errors
    assert report["hostSources"] == {"app.test": "site/site-tls"}
    assert errors == ["site/mixed: mixed ordinary and undeclared hosts"]
    assert not any(e.startswith("missing route owner") for e in errors)
    assert not report["namedGetRules"]


def test_duplicate_certificate_writer_is_an_independent_blocker() -> None:
    second = copy.deepcopy(CERT)
    _map(second["metadata"])["name"] = "other-writer"
    report = inventory(CAT, [ING, PATH, CERT, second])
    assert report["errors"] == ["app.test: expected one Certificate writer, found 2"]
    assert not report["namedGetRules"]


def test_healthy_observed_alias_cannot_redirect_a_reviewed_secret_pin() -> None:
    """A healthy observed alias cannot redirect a reviewed secret pin.

    The tampered catalog is internally consistent, just not
    independently approved.
    """
    from ci.quality.public_tls_pins import compare

    catalog = copy.deepcopy(CAT)
    _map(_map(_map(catalog["hosts"])["site"])["app.test"])["tlsSourceName"] = "site-tls"
    items = copy.deepcopy([ING, PATH, CERT])
    assert compare(catalog, items) == {
        "sources": {"site/site-tls": ["app.test"]},
        "errors": [],
    }
    items_tls = _objects(_map(_map(items[0])["spec"])["tls"])
    _map(items_tls[0])["secretName"] = "unreviewed"
    _map(_map(items[2])["spec"])["secretName"] = "unreviewed"
    assert not inventory(catalog, items)["errors"]
    assert compare(catalog, items) == {
        "sources": {},
        "errors": ["app.test: observed source differs from reviewed pin"],
    }


@pytest.mark.parametrize(
    "change", ["missing", "ambiguous", "non-web", "namespace-path"]
)
def test_no_partial_or_cross_namespace_reader_plan(change: str) -> None:
    from ci.quality.public_tls_pins import compare

    catalog = copy.deepcopy(CAT)
    site = _map(_map(_map(catalog["hosts"])["site"])["app.test"])
    site["tlsSourceName"] = "site-tls"
    if change == "missing":
        del site["tlsSourceName"]
    elif change == "ambiguous":
        _map(_map(_map(catalog["hosts"])["files"])["app.test"])["tlsSourceName"] = (
            "another"
        )
    elif change == "non-web":
        _map(_map(_map(catalog["hosts"])["transit"])["vpn.test"])["tlsSourceName"] = (
            "nope"
        )
    else:
        site["tlsSourceName"] = "other/site-tls"
    report = compare(catalog, [ING, PATH, CERT])
    assert report["errors"]
    assert not report["sources"]


def _helm_file_arg(
    sources: Iterable[object], repo: str, root: Path, chart: Path, file_ref: object
) -> Path:
    """Resolve one Helm value file reference, requiring the reviewed values source."""
    f = cast("str", file_ref)
    if f.startswith("$values/"):
        assert any(
            _map(s).get("ref") == "values" and _map(s)["repoURL"] == repo
            for s in sources
        )
        return root / f.removeprefix("$values/")
    return chart / f


def _helm_parameter_args(parameters: Iterable[object]) -> list[str]:
    """Flatten reviewed Helm parameters into exact template switches."""
    args: list[str] = []
    for param in parameters:
        p = _map(param)
        args.extend(
            [
                "--set-string" if p.get("forceString") else "--set",
                cast("str", p["name"]) + "=" + cast("str", p["value"]),
            ]
        )
    return args


def _release_tls_objects(app: str) -> Iterator[tuple[str, dict[str, object]]]:
    import subprocess

    import yaml

    from ci.quality.public_web import ROOT

    spec = _map(
        yaml.safe_load((ROOT / "deploy/argocd/apps" / f"{app}.yaml").read_text())[
            "spec"
        ]
    )
    sources = _objects(spec.get("sources") or [spec["source"]])
    repo = "https://github.com/alchemmist/homelab.git"
    ns = cast("str", _map(spec["destination"])["namespace"])
    for src in sources:
        source = _map(src)
        assert source["repoURL"] == repo
        assert source["targetRevision"] == "main"
        if "ref" in source:
            assert source["ref"] == "values"
            assert "path" not in source
            continue
        chart = ROOT / cast("str", source["path"])
        if not (chart / "Chart.yaml").is_file():
            assert source["path"] == "deploy/storage/grafana-socrat5"
            assert all(
                d["kind"] in {"PersistentVolume", "PersistentVolumeClaim"}
                for d in yaml.safe_load_all((chart / "volume.yaml").read_text())
                if d
            )
            continue
        helm = _map(source.get("helm", {}))
        assert set(helm) <= {"releaseName", "parameters", "valueFiles", "valuesObject"}
        args = [
            "helm",
            "template",
            cast("str", helm.get("releaseName", app)),
            str(chart),
            "-n",
            ns,
        ]
        for file_entry in _objects(helm.get("valueFiles", [])):
            file = _helm_file_arg(sources, repo, ROOT, chart, file_entry)
            args.extend(["-f", str(file)])
        values = None
        if "valuesObject" in helm:
            assert isinstance(helm["valuesObject"], dict)
            values = yaml.safe_dump(helm["valuesObject"])
            args.extend(["-f", "-"])
        args.extend(_helm_parameter_args(_objects(helm.get("parameters", []))))
        for doc in yaml.safe_load_all(
            subprocess.check_output(args, input=values, text=True)
        ):
            if not doc:
                continue
            d = _map(doc)
            if d["kind"] in {"Ingress", "Certificate"}:
                yield cast("str", _map(d["metadata"]).get("namespace", ns)), d


def _kosm_tls_objects() -> Iterator[tuple[str, dict[str, object]]]:
    """Independently inspect TLS references on chart-backed Kosm releases."""
    releases = {
        "socrat-bot",
        "socrat-home",
        "harbor",
        "authentik",
        "rancher",
        "rancher-public-entry",
    }
    targets = [
        target
        for target in argocd_targets()[0]
        if target["source"] == "kosm.toml" and target["release"] in releases
    ]
    assert {target["release"] for target in targets} == releases
    for target in targets:
        docs = render(target)
        assert docs is not None, target["id"]
        for doc in docs:
            if doc["kind"] in {"Ingress", "Certificate"}:
                yield (
                    cast(
                        "str",
                        _map(doc["metadata"]).get("namespace", target["namespace"]),
                    ),
                    doc,
                )


def test_reviewed_tls_pins_agree_with_separately_rendered_releases() -> None:
    """Verify each reference, route owner and unique issuance request independently.

    The external archive render is independently repeatable, not
    fetched by CI.
    """
    from collections import defaultdict
    from itertools import chain

    import yaml

    from ci.quality.public_web import CATALOG

    apps = [
        "blog",
        "cats",
        "format-quorum",
        "grafana-mcp",
        "img-proxy",
        "lms",
        "monori",
        "n8n",
        "pr-agent",
        "remark42",
        "schoolbot",
        "spi-triage",
        "syncthing",
        "umami",
        "uptime-kuma",
        "venice-api",
        "wiki-runtime",
        "wishlist",
        "litellm",
        "litellm-infra",
        "open-webui",
        "searxng",
        "grafana",
        "openhands",
        "netbird",
        "rustfs",
    ]
    policy = yaml.safe_load(CATALOG.read_text())["hosts"]
    pinned = {
        (ns, host, settings["tlsSourceName"])
        for ns, hosts in policy.items()
        for host, settings in hosts.items()
        if "tlsSourceName" in settings
    }
    routes: set[tuple[str, str]] = set()
    refs: set[tuple[str, str, str]] = set()
    writers = defaultdict(list)
    argo_objects = chain.from_iterable(_release_tls_objects(app) for app in apps)
    for ns, d in chain(argo_objects, _kosm_tls_objects()):
        spec = _map(d["spec"])
        meta = _map(d["metadata"])
        if d["kind"] == "Certificate":
            issuer_ref = _map(spec["issuerRef"])
            writers[ns, spec["secretName"]].append(
                (
                    issuer_ref["kind"],
                    issuer_ref["name"],
                    frozenset(_names(spec["dnsNames"])),
                )
            )
            continue
        if spec.get("ingressClassName") != "traefik":
            continue
        routes.update(
            (ns, cast("str", _map(r)["host"])) for r in _objects(spec["rules"])
        )
        for tls in _objects(spec.get("tls", [])):
            tls_map = _map(tls)
            for host in _names(tls_map["hosts"]):
                if (
                    _map(_map(policy.get(ns, {})).get(host, {})).get("route", "web")
                    == "web"
                ):
                    refs.add((ns, host, cast("str", tls_map["secretName"])))
            issuer = _map(meta.get("annotations", {})).get(
                "cert-manager.io/cluster-issuer"
            )
            if issuer:
                writers[ns, tls_map["secretName"]].append(
                    ("ClusterIssuer", issuer, frozenset(_names(tls_map["hosts"])))
                )
    from ci.quality.public_argocd_tls import owner

    external = owner()
    assert refs | {external} == pinned
    ordinary = {
        h
        for hosts in policy.values()
        for h, p in _map(hosts).items()
        if _map(p).get("route", "web") == "web"
    }
    assert {h for _, h, _ in pinned} == ordinary
    assert len(pinned) == len(ordinary)
    pinned = refs
    assert {(ns, host) for ns, host, _ in pinned} <= routes
    for ns, key in {(ns, key) for ns, _, key in pinned}:
        sans = frozenset(h for n, h, k in pinned if (n, k) == (ns, key))
        assert writers[ns, key] == [("ClusterIssuer", "letsencrypt-http01", sans)]


def test_unreviewed_external_chart_is_rejected_before_helm(tmp_path: Path) -> None:
    from ci.quality.public_argocd_tls import verify

    wrong = tmp_path / "not-chart.tgz"
    wrong.write_bytes(b"fixture")
    with pytest.raises(ValueError, match="unreviewed Argo CD chart"):
        verify(wrong)


@pytest.mark.parametrize(
    "payload", ["[]", "{}", '{"items":null}', '{"items":[{}]}', "invalid"]
)
def test_pin_cli_rejects_malformed_input_without_dump(
    payload: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io
    import json
    import sys

    from ci.quality import public_tls_pins as pins

    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    assert pins.main() == 1
    assert json.loads(capsys.readouterr().out) == {
        "sources": {},
        "errors": ["invalid catalog or Kubernetes List input"],
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("dnsNames", ["app.test", "app.test"]),
        ("uris", ["urn:fixture:other"]),
        ("ipAddresses", ["192.0.2.1"]),
    ],
)
def test_pin_plan_checks_exact_requested_identity_set(
    field: str, value: list[str]
) -> None:
    from ci.quality.public_tls_pins import compare

    catalog = copy.deepcopy(CAT)
    _map(_map(_map(catalog["hosts"])["site"])["app.test"])["tlsSourceName"] = "site-tls"
    cert = copy.deepcopy(CERT)
    _map(cert["spec"])[field] = value
    assert not inventory(catalog, [ING, PATH, cert])["errors"]
    result = compare(catalog, [ING, PATH, cert])
    assert result["sources"] == {}
    assert "site/site-tls: requested SAN set differs from reviewed source" in _messages(
        result["errors"]
    )


def test_missing_writer_destination_is_localized_and_blocks_all_reads() -> None:
    from ci.quality.public_tls_pins import compare

    cert = copy.deepcopy(CERT)
    del _map(cert["spec"])["secretName"]
    _map(cert["metadata"])["name"] = "broken-writer"
    catalog = copy.deepcopy(CAT)
    _map(_map(_map(catalog["hosts"])["site"])["app.test"])["tlsSourceName"] = "site-tls"
    result = compare(catalog, [ING, PATH, cert])
    assert result == {
        "sources": {},
        "errors": [
            "app.test: expected one Certificate writer, found 0",
            "site/broken-writer: Certificate missing secretName",
        ],
    }


@pytest.mark.parametrize("index", [0, 1, 2])
def test_terminating_binding_withholds_named_reads(index: int) -> None:
    items = copy.deepcopy([ING, PATH, CERT])
    _map(_map(items[index])["metadata"])["deletionTimestamp"] = "2030-01-01T00:00:00Z"
    report = inventory(CAT, items)
    assert not report["namedGetRules"]
    assert any(
        "terminating TLS source object" in error
        for error in _messages(report["errors"])
    )
