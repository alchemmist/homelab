"""Check replica equality against rendered resources, not names of known sites."""

import json
import re
import subprocess
from typing import cast

import pytest
import yaml
from jinja2 import Environment, select_autoescape

from ci.quality.public_web import CATALOG, ROOT, replica_values

REJECTED_FINDINGS = 3


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered resource value to its mapping."""
    return cast("dict[str, object]", value)


def _mappings(value: object) -> "list[dict[str, object]]":
    """Narrow one rendered resource value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


def _normalized_zone(
    zone_text: str, expected: set[str], public_ip: object
) -> "tuple[list[str], list[str]]":
    """Return the zone lines with managed A records self-normalized, plus hosts."""
    normalized: list[str] = []
    observed: list[str] = []
    for line in zone_text.splitlines():
        fields = line.split()
        host = (
            ("alchemmist.xyz" if fields[:1] == ["@"] else fields[0] + ".alchemmist.xyz")
            if fields
            else None
        )
        if host in expected and fields[1:3] == ["IN", "A"]:
            assert fields[3:] == [public_ip]
            observed.append(str(host))
            normalized.append(f"{host} SELF")
        else:
            normalized.append(line)
    return normalized, observed


def test_every_replica_is_the_same_except_placement_and_local_a() -> None:
    """A new location with an unknown label must not require any routing code change."""
    catalog = yaml.safe_load(CATALOG.read_text())
    candidates = [
        *catalog["replicas"].values(),
        {"node": "example-worker", "publicIP": "192.0.2.10"},
    ]
    baseline: tuple[list[dict[str, object]], dict[str, list[str]]] | None = None
    for instance in candidates:
        values = replica_values(catalog, instance, 2026112601)
        publications = cast("dict[str, list[str]]", values["publications"])
        text = subprocess.check_output(
            [
                "helm",
                "template",
                "entry",
                str(ROOT / "deploy/public-web/replica"),
                "--set",
                "stage=web-and-dns",
                "-n",
                "public-entry",
                "-f",
                "-",
            ],
            input=json.dumps(values),
            text=True,
        )
        docs = [doc for doc in yaml.safe_load_all(text) if doc]
        (cm,) = [doc for doc in docs if doc["kind"] == "ConfigMap"]
        (dep,) = [doc for doc in docs if doc["kind"] == "Deployment"]
        pod = dep["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert [
            c["name"]
            for c in pod["containers"]
            if any(m["name"] == "api" for m in c.get("volumeMounts", []))
        ] == ["traefik"]
        (dns,) = [c for c in pod["containers"] if c["name"] == "coredns"]
        (service,) = [d["spec"] for d in docs if d["kind"] == "Service"]
        port = dns["readinessProbe"]["tcpSocket"]["port"]
        assert f":{port} {{" in cm["data"]["Corefile"]
        assert service["type"] == "ClusterIP"
        labels = dep["spec"]["template"]["metadata"]["labels"]
        assert service["selector"] == {"app.kubernetes.io/instance": "entry"}
        assert service["selector"].items() <= labels.items()
        assert labels["homelab.alchemmist.xyz/public-entry-controller"] == "true"
        assert {(p["protocol"], p["port"], p["targetPort"]) for p in service["ports"]} == {
            ("TCP", 53, port),
            ("UDP", 53, port),
        }
        assert pod.pop("nodeSelector") == {"kubernetes.io/hostname": instance["node"]}
        dep["spec"]["template"]["metadata"].pop("annotations")
        expected = {
            host
            for names in catalog["hosts"].values()
            for host, policy in names.items()
            if policy.get("route", "web") == "web" and policy["dns"] == "managed"
        }
        zone_text = cast("str", cm["data"]["db.alchemmist.xyz"])
        normalized, observed = _normalized_zone(zone_text, expected, instance["publicIP"])
        assert sorted(observed) == sorted(expected)
        cm["data"]["db.alchemmist.xyz"] = normalized
        assert any(line.startswith("vpn IN A ") for line in normalized)
        assert set(publications) == {
            d["metadata"]["namespace"] for d in docs if d["kind"] == "Role"
        }
        (controller,) = [c for c in pod["containers"] if c["name"] == "traefik"]
        assert (
            "--providers.kubernetesingress.labelselector=homelab.alchemmist.xyz/public-web"
            " in (true,reviewed)" in controller["args"]
        )
        prefix = "--providers.kubernetesingress.namespaces="
        (scope,) = [
            arg.removeprefix(prefix) for arg in controller["args"] if arg.startswith(prefix)
        ]
        assert set(scope.split(",")) == set(publications)
        assert {d["metadata"]["namespace"] for d in docs if d["kind"] == "RoleBinding"} == set(
            scope.split(",")
        )
        assert not {"postgres", "redis", "netbird-pilot"}.intersection(scope.split(","))
        assert "inform.sch1357.ru" in publications["schoolbot"]
        assert "bot.sch1357.ru" not in publications["schoolbot"]
        assert "monori.alchemmist.xyz" in publications["monori"]
        if baseline is None:
            baseline = docs, publications
        assert (docs, publications) == baseline


def test_replica_cannot_override_host_or_namespace_scope() -> None:
    """Inventory entries only supply placement and IP."""
    catalog = yaml.safe_load(CATALOG.read_text())
    with pytest.raises(ValueError, match="only node and publicIP"):
        replica_values(catalog, {**catalog["replicas"]["home"], "watchNamespaces": ["blog"]}, 1)


def test_route_gate_checks_every_owner_not_just_host_presence() -> None:
    """Reject missing owner opt-in, overlapping rules and accidental fixed relay selection."""
    from ci.quality.public_route_gate import LABEL, findings

    catalog = {"hosts": {"app": {"web.test": {}, "fixed.test": {"route": "fixed-relay"}}}}

    def ingress(name: str, host: str, path: str, *, selected: bool) -> dict[str, object]:
        return {
            "metadata": {
                "namespace": "app",
                "name": name,
                "labels": {LABEL: str(selected).lower()},
            },
            "spec": {
                "ingressClassName": "traefik",
                "rules": [
                    {
                        "host": host,
                        "http": {"paths": [{"path": path, "pathType": "Exact"}]},
                    }
                ],
            },
        }

    root = ingress("root", "web.test", "/", selected=True)
    extra = ingress("extra", "web.test", "/other", selected=True)
    fixed = ingress("relay", "fixed.test", "/", selected=False)
    assert not findings(catalog, [root, extra, fixed])
    _g(extra["metadata"])["labels"] = {}
    fixed_metadata = _g(fixed["metadata"])
    _g(fixed_metadata["labels"])[LABEL] = "true"
    assert (
        len(
            findings(catalog, [root, extra, fixed, ingress("copy", "web.test", "/", selected=True)])
        )
        == REJECTED_FINDINGS
    )

    root_rule = _mappings(_g(root["spec"])["rules"])[0]
    root_paths = _mappings(_g(root_rule["http"])["paths"])
    del _g(root_paths[0])["pathType"]
    assert findings(catalog, [root]) == ["invalid path or pathType: app/root web.test"]

    parent = ingress("parent", "web.test", "/foo", selected=True)
    parent_rule = _mappings(_g(parent["spec"])["rules"])[0]
    parent_paths = _mappings(_g(parent_rule["http"])["paths"])
    _g(parent_paths[0])["pathType"] = "Prefix"
    assert not findings(catalog, [parent, ingress("other", "web.test", "/foobar", selected=True)])
    assert findings(catalog, [parent, ingress("child", "web.test", "/foo/bar", selected=True)])[
        0
    ].startswith("review intersecting paths:")

    stale = ingress("stale", "typo.test", "/", selected=True)
    assert "unexpected selected host: app/stale typo.test" in findings(catalog, [stale])


def test_http01_selector_labels_only_catalogued_web_challenges() -> None:
    """Render the bootstrap issuer, retaining its unlabeled default solver."""
    plays = yaml.safe_load((ROOT / "ansible/playbooks/k3s.yml").read_text())
    (task,) = [
        t
        for play in plays
        for t in play.get("tasks", [])
        if t.get("name") == "Create Let's Encrypt ClusterIssuer"
    ]
    catalog = yaml.safe_load(CATALOG.read_text())
    env = Environment(
        autoescape=select_autoescape(
            enabled_extensions=("no.jinja",), default_for_string=False, default=False
        )
    )
    env.filters["to_json"] = json.dumps

    def render_issuer(inventory: dict[str, object]) -> dict[str, object]:
        name = "public-http01-issuer.yaml.j2"
        assert (
            task["ansible.builtin.command"]["stdin"]
            == "{{ lookup('ansible.builtin.template', '" + name + "') }}"
        )
        template = (ROOT / "ansible/playbooks/templates" / name).read_text()
        return cast(
            "dict[str, object]",
            yaml.safe_load(
                env.from_string(template).render(
                    issuer_catalog=inventory, letsencrypt_email="test@example.org"
                )
            ),
        )

    issuer = render_issuer(catalog)
    acme = _g(_g(issuer["spec"])["acme"])
    scoped, fallback = _mappings(acme["solvers"])
    assert set(_g(_g(scoped["selector"])["dnsNames"])) == {
        host
        for hosts in catalog["hosts"].values()
        for host, policy in hosts.items()
        if policy.get("route", "web") == "web"
    }
    http01 = _g(scoped["http01"])
    ingress_tpl = _g(_g(http01["ingress"])["ingressTemplate"])
    assert _g(_g(ingress_tpl["metadata"])["labels"]) == {
        "homelab.alchemmist.xyz/public-web": "true"
    }
    assert fallback == {"http01": {"ingress": {"ingressClassName": "traefik"}}}
    assert isinstance(_g(scoped["selector"])["dnsNames"], list)
    empty_issuer = render_issuer({"hosts": {}})
    assert _mappings(_g(_g(empty_issuer["spec"])["acme"])["solvers"]) == [fallback]


@pytest.mark.parametrize(
    ("value", "eligible"),
    [("reviewed", True), ("true", True), ("false", False), ("", False)],
)
def test_existing_reviewed_owner_label(value: str, eligible: object) -> None:
    """Respect both explicit owner markers, never just the label's presence."""
    from ci.quality.public_route_gate import LABEL, findings

    owner = {
        "metadata": {"namespace": "example", "name": "app", "labels": {LABEL: value}},
        "spec": {
            "ingressClassName": "traefik",
            "rules": [
                {
                    "host": "app.example",
                    "http": {"paths": [{"path": "/", "pathType": "Prefix"}]},
                }
            ],
        },
    }
    assert (not findings({"hosts": {"example": {"app.example": {}}}}, [owner])) is eligible


def test_default_authority_rehearsal_has_no_kubernetes_or_backend_identity() -> None:
    catalog = yaml.safe_load(CATALOG.read_text())
    for instance in catalog["replicas"].values():
        values = replica_values(catalog, instance, 2026112601)
        args = [
            "helm",
            "template",
            "entry",
            str(ROOT / "deploy/public-web/replica"),
            "-f",
            "-",
        ]
        docs = list(
            yaml.safe_load_all(subprocess.check_output(args, input=json.dumps(values), text=True))
        )
        assert sorted(d["kind"] for d in docs) == [
            "ConfigMap",
            "Deployment",
            "NetworkPolicy",
            "Service",
        ]
        (dep,) = [d for d in docs if d["kind"] == "Deployment"]
        pod = dep["spec"]["template"]["spec"]
        assert (
            "homelab.alchemmist.xyz/public-entry-controller"
            not in dep["spec"]["template"]["metadata"]["labels"]
        )
        assert pod["automountServiceAccountToken"] is False
        assert "serviceAccountName" not in pod
        assert not pod.get("hostNetwork")
        assert [v["name"] for v in pod["volumes"]] == ["dns"]
        assert [c["name"] for c in pod["containers"]] == ["coredns"]
        (service,) = [d["spec"] for d in docs if d["kind"] == "Service"]
        assert service["type"] == "ClusterIP"
        assert {(p["port"], p["protocol"]) for p in service["ports"]} == {
            (53, "TCP"),
            (53, "UDP"),
        }


def test_gitops_dns_bundle_matches_private_chart_without_public_or_api_access() -> None:
    from ci.quality.private_dns_fleet import NAMESPACE, OUTPUT, render

    assert OUTPUT.read_text() == render()
    resources = list(yaml.safe_load_all(OUTPUT.read_text()))
    inventory = yaml.safe_load(CATALOG.read_text())["replicas"]
    assert len(resources) == 4 * len(inventory)
    assert all(r["metadata"]["namespace"] == NAMESPACE for r in resources)
    for name, node in inventory.items():
        release = "authority-" + name
        docs = {
            r["kind"]: r
            for r in resources
            if r["metadata"]["name"]
            in {release, release + "-stage", release + "-dns", release + "-probe"}
        }
        assert set(docs) == {"NetworkPolicy", "ConfigMap", "Service", "Deployment"}
        pod = docs["Deployment"]["spec"]["template"]["spec"]
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": node["node"]}
        pod_containers = _mappings(pod["containers"])
        assert len(pod_containers) == 1
        assert pod_containers[0]["name"] == "coredns"
        assert pod["automountServiceAccountToken"] is False
        policy = docs["NetworkPolicy"]["spec"]
        assert set(policy["policyTypes"]) == {"Ingress", "Egress"}
        assert policy["egress"] == []
        assert policy["ingress"] == [
            {
                "from": [
                    {
                        "podSelector": {
                            "matchLabels": {"homelab.alchemmist.xyz/public-entry-probe": "true"}
                        }
                    }
                ]
            }
        ]
        assert docs["Service"]["spec"]["type"] == "ClusterIP"
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/private-dns-fleet.yaml").read_text())["spec"]
    assert ROOT / app["source"]["path"] == OUTPUT.parent
    assert app["destination"]["namespace"] == NAMESPACE


def test_shared_file_provider_matches_every_dns_publication() -> None:
    """The shared candidate cannot silently omit an app or acquire a site-only hostname."""
    graph = json.loads((ROOT / "deploy/public-web/shared-candidate/routes.json").read_text())
    catalog = cast("dict[str, object]", yaml.safe_load(CATALOG.read_text()))
    routed = set()
    for router in graph["http"]["routers"].values():
        match = re.match(r"^Host\(`([^`]+)`\)(?: && |$)", router["rule"])
        assert match
        assert router["tls"] == {}
        assert router["entryPoints"] == ["websecure"]
        routed.add(match[1])
    for instance in _mappings(_g(catalog["replicas"]).values()):
        publications = cast(
            "dict[str, list[str]]", replica_values(catalog, instance, 1)["publications"]
        )
        assert routed == {host for hosts in publications.values() for host in hosts}
