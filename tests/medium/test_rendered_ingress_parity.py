"""Compare the rendered Argo CD frontend routes against the entrance catalog.

Rendered Kubernetes documents are arbitrarily nested YAML mappings, so this
module pins the strict ``Doc`` projection from tests/support/entry_route_view.py:
every nested read goes through a single cast and the leaves stay exact-key
assertions.
"""

import re
import subprocess
from pathlib import Path
from typing import cast

import pytest
import yaml

Doc = dict[str, "Doc | object"]

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "deploy/public-web/entrances.yaml"


@pytest.fixture(scope="module")
def shared_entry_documents() -> "list[Doc]":
    """Render the Kustomize source of the shared-entry Argo CD Application."""
    app_path = ROOT / "deploy/argocd/apps/shared-entry-private.yaml"
    spec = yaml.safe_load(app_path.read_text())["spec"]
    source = spec.get("source")
    assert isinstance(source, dict), "shared-entry-private must declare a single spec.source"
    assert not spec.get("sources"), "shared-entry-private must declare a single spec.source"
    path = source.get("path")
    assert isinstance(path, str), (
        "shared-entry-private must declare a Kustomize directory in spec.source.path"
    )
    assert path.strip(), (
        "shared-entry-private must declare a Kustomize directory in spec.source.path"
    )
    rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / path)], text=True)
    return [cast("Doc", doc) for doc in yaml.safe_load_all(rendered) if doc]


def frontend(
    name: str, key: str, router: str, entry: str, *, kosm_wildcard: bool | None = None
) -> str:
    """Render one frontend chart and return the SNI router rule it produces."""
    app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())["spec"]
    source = app["source"]
    helm = source["helm"]
    chart = ROOT / source["path"]
    assert helm["parameters"] == []
    assert [(chart / f).resolve() for f in helm["valueFiles"]] == [CATALOG]
    values = dict(helm["valuesObject"])
    if kosm_wildcard is not None:
        values["kosmWildcardSNI"] = kosm_wildcard
    result = subprocess.run(
        [
            "helm",
            "template",
            helm["releaseName"],
            str(chart),
            "-n",
            app["destination"]["namespace"],
            "-f",
            str(CATALOG),
            "-f",
            "-",
        ],
        input=yaml.safe_dump(values),
        capture_output=True,
        text=True,
        check=True,
    )
    (tcp,) = [
        yaml.safe_load(doc["data"][key])["tcp"]
        for doc in yaml.safe_load_all(result.stdout)
        if doc and key in doc.get("data", {})
    ]
    route = tcp["routers"][router]
    assert entry in route["entryPoints"]
    assert route["tls"] == {"passthrough": True}
    assert tcp["services"][route["service"]]["loadBalancer"]["servers"] == [
        {"address": "local-entrance.public-entry-private.svc.cluster.local.:443"}
    ]
    rule: str = route["rule"]
    return rule


def check(site: str, rule: str, names: "set[str]") -> None:
    """Assert one router rule matches exactly the managed host names."""
    expected = {f"HostSNI(`{name}`)" for name in names}
    actual = set(rule.split(" || "))
    assert actual == expected, (
        f"{site}: missing={sorted(expected - actual)} extra={sorted(actual - expected)}"
    )


def test_rendered_entrance_parity(shared_entry_documents: list[Doc]) -> None:
    """All managed web entrances must serve the same host set across frontends."""
    catalog = yaml.safe_load(CATALOG.read_text())
    names = {
        name
        for hosts in catalog["hosts"].values()
        for name, row in hosts.items()
        if row["dns"] == "managed" and row.get("route", "web") == "web"
    }
    assert names, "Public entrance catalog has no managed web hosts"

    (home_route,) = (
        doc
        for doc in shared_entry_documents
        if cast("str", doc["kind"]) == "IngressRouteTCP"
        and cast("str", cast("Doc", doc["metadata"])["name"]) == "home-local-web"
    )
    home = cast("Doc", home_route["spec"])
    assert home["tls"] == {"passthrough": True}
    assert home["entryPoints"] == ["sharedweb"]
    home_route_entry = cast("list[Doc]", home["routes"])[0]
    assert home_route_entry["services"] == [
        {"name": "local-entrance", "port": 443, "nativeLB": True}
    ]
    check("HOME", cast("str", home_route_entry["match"]), names)
    nl = frontend("traefik-edge", "routes.yaml", "nl-managed", "nl-public", kosm_wildcard=False)
    check("NL", nl, names)
    check(
        "Moscow",
        frontend("traefik-moscow", "monori.yaml", "managed-web", "sharedweb", kosm_wildcard=False),
        names,
    )
    lost = "sync.socrat.alchemmist.xyz"
    with pytest.raises(AssertionError, match=r"NL: missing=.*sync\.socrat"):
        check(
            "NL",
            " || ".join(term for term in nl.split(" || ") if lost not in term),
            names,
        )


def test_kosm_wildcard_staging_routes_match(shared_entry_documents: list[Doc]) -> None:
    """The staged listeners accept exactly the same one-label Kosm suffix."""
    catalog = yaml.safe_load(CATALOG.read_text())
    rule = catalog["kosmWildcardSNIRule"]
    resources = {
        (cast("str", doc["kind"]), cast("str", cast("Doc", doc["metadata"])["name"])): doc
        for doc in shared_entry_documents
    }
    home = resources["IngressRouteTCP", "home-kosm-sandbox"]
    service = resources["Service", "kosm-public-ingress"]
    network = resources["NetworkPolicy", "shared-entry-kosm-transport"]
    deployment = resources["Deployment", "shared-entry-green"]
    pod_spec = cast("Doc", cast("Doc", cast("Doc", deployment["spec"])["template"])["spec"])
    volumes = cast("list[Doc]", pod_spec["volumes"])
    graph = next(volume for volume in volumes if cast("str", volume["name"]) == "graph")
    sources = cast("list[Doc]", cast("Doc", graph["projected"])["sources"])
    config_names = [
        cast("str", cast("Doc", item["configMap"])["name"])
        for item in sources
        if "configMap" in item
    ]
    assert len(config_names) == 1, "shared-entry-green graph must mount one ConfigMap"
    config = resources["ConfigMap", config_names[0]]
    assert cast("str", cast("Doc", config["metadata"])["namespace"]) == cast(
        "str", cast("Doc", deployment["metadata"])["namespace"]
    )
    config_data = cast("Doc", config["data"])
    assert "kosm.yaml" in config_data, "shared-entry-green graph is missing the Kosm routes"
    tcp = yaml.safe_load(cast("str", config_data["kosm.yaml"]))["tcp"]

    home_route = cast("list[Doc]", cast("Doc", home["spec"])["routes"])[0]
    home_match = cast("str", home_route["match"])
    assert home_match == rule
    sandbox = cast("Doc", cast("Doc", cast("Doc", tcp)["routers"])["kosm-sandbox"])
    assert cast("str", sandbox["rule"]) == rule
    service_port = cast("list[Doc]", cast("Doc", service["spec"])["ports"])[0]
    assert service_port["targetPort"] == "websecure"
    egress_port = cast("list[Doc]", cast("Doc", network["spec"])["egress"])[0]
    assert egress_port["ports"] == [{"protocol": "TCP", "port": "websecure"}]

    for name, key, router, entry in [
        ("traefik-edge", "routes.yaml", "nl-managed", "nl-public"),
        ("traefik-moscow", "monori.yaml", "managed-web", "sharedweb"),
    ]:
        baseline = frontend(name, key, router, entry, kosm_wildcard=False)
        staged = frontend(name, key, router, entry)
        assert set(staged.split(" || ")) - set(baseline.split(" || ")) == {rule}
        assert set(baseline.split(" || ")) <= set(staged.split(" || "))

    expression = rule.removeprefix("HostSNIRegexp(`").removesuffix("`)")
    assert re.fullmatch(expression, "hello.apps.socrat.alchemmist.xyz")
    assert re.fullmatch(expression, "canary.apps.socrat.alchemmist.xyz")
    assert not re.fullmatch(expression, "nested.hello.apps.socrat.alchemmist.xyz")
    assert not re.fullmatch(expression, "hello.socrat.alchemmist.xyz")


def test_observer_idp_alias_targets_the_private_entrance_service() -> None:
    """The observer keeps its TLS hostname but routes to the pinned Service IP."""
    chart = ROOT / "deploy/platform/rancher/public-entry"
    output = subprocess.check_output(
        [
            "helm",
            "template",
            "rancher-public-entry",
            str(chart),
            "-n",
            "cattle-system",
            "-f",
            str(chart / "alert-graphs.values.yaml"),
        ],
        text=True,
    )
    cron = next(
        doc
        for doc in yaml.safe_load_all(output)
        if doc and doc["kind"] == "CronJob" and doc["metadata"]["name"] == "observer-membership"
    )
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    service = next(
        doc
        for doc in yaml.safe_load_all(
            (ROOT / "deploy/public-web/shared-candidate/local-client.yaml").read_text()
        )
        if doc["kind"] == "Service" and doc["metadata"]["name"] == "local-entrance"
    )
    assert {
        "ip": service["spec"]["clusterIP"],
        "hostnames": ["auth.socrat.alchemmist.xyz"],
    } in pod["hostAliases"]
