"""Compare the rendered Argo CD frontend routes against the entrance catalog."""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "deploy/public-web/entrances.yaml"


@pytest.fixture(scope="module")
def shared_entry_documents():
    """Render the Kustomize source of the shared-entry Argo CD Application."""
    app_path = ROOT / "deploy/argocd/apps/shared-entry-private.yaml"
    spec = yaml.safe_load(app_path.read_text())["spec"]
    source = spec.get("source")
    assert isinstance(source, dict) and not spec.get("sources"), (
        "shared-entry-private must declare a single spec.source"
    )
    path = source.get("path")
    assert isinstance(path, str) and path.strip(), (
        "shared-entry-private must declare a Kustomize directory in spec.source.path"
    )
    rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / path)], text=True)
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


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


def test_rendered_entrance_parity(shared_entry_documents) -> None:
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
        doc for doc in shared_entry_documents
        if doc["kind"] == "IngressRouteTCP" and doc["metadata"]["name"] == "home-local-web"
    )
    home = home_route["spec"]
    assert home["tls"] == {"passthrough": True}
    assert home["entryPoints"] == ["sharedweb"]
    assert home["routes"][0]["services"] == [
        {"name": "local-entrance", "port": 443, "nativeLB": True}
    ]
    check("HOME", home["routes"][0]["match"], names)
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


def test_kosm_wildcard_staging_routes_match(shared_entry_documents):
    """The staged listeners accept exactly the same one-label Kosm suffix."""
    catalog = yaml.safe_load(CATALOG.read_text())
    rule = catalog["kosmWildcardSNIRule"]
    resources = {(doc["kind"], doc["metadata"]["name"]): doc for doc in shared_entry_documents}
    home = resources["IngressRouteTCP", "home-kosm-sandbox"]
    service = resources["Service", "kosm-public-ingress"]
    network = resources["NetworkPolicy", "shared-entry-kosm-transport"]
    deployment = resources["Deployment", "shared-entry-green"]
    pod_spec = deployment["spec"]["template"]["spec"]
    graph = next(volume for volume in pod_spec["volumes"] if volume["name"] == "graph")
    config_names = [
        item["configMap"]["name"]
        for item in graph["projected"]["sources"]
        if "configMap" in item
    ]
    assert len(config_names) == 1, "shared-entry-green graph must mount one ConfigMap"
    config = resources["ConfigMap", config_names[0]]
    assert config["metadata"]["namespace"] == deployment["metadata"]["namespace"]
    assert "kosm.yaml" in config["data"], "shared-entry-green graph is missing the Kosm routes"
    tcp = yaml.safe_load(config["data"]["kosm.yaml"])["tcp"]

    assert home["spec"]["routes"][0]["match"] == rule
    assert tcp["routers"]["kosm-sandbox"]["rule"] == rule
    assert service["spec"]["ports"][0]["targetPort"] == "websecure"
    assert network["spec"]["egress"][0]["ports"] == [{"protocol": "TCP", "port": "websecure"}]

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
    assert re.fullmatch(expression, "kosm-wildcard-entrance-admission-canary-probe.apps.socrat.alchemmist.xyz")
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
        if doc
        and doc["kind"] == "CronJob"
        and doc["metadata"]["name"] == "observer-membership"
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
