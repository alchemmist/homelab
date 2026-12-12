"""Exercise real owner inputs, not mocked adapter imports.

REJECTED_OWNER_MESSAGES holds the exact reviewed rejection messages
each owner adapter must emit when its Deployment appears under no
namespace or a foreign one.
"""

import re

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry import route_cli

FRONTEND_SERVICE_PORT = 443
FRONTEND_CONTAINER_PORT = 8443
FIXTURE_NETWORK_POLICY_COUNT = 2
FIXTURE_EGRESS_RULE_COUNT = 2
FIXTURE_DOCUMENT_COUNT = 6
REJECTED_OWNER_MESSAGES = (
    "blog owner drift",
    "Monori frontend owner contract not admitted",
    "unsupported Wishlist owner objects",
    "unreviewed LMS owner",
    "unreviewed formatter owner set",
    "unsupported Remark42 owner render",
    "Unsupported img-proxy owner contract",
    "unsupported Umami owner render",
    "Unreviewed PR Agent owner inputs",
    "Unreviewed PR Agent owner identity",
    "unreviewed Venice HTTP bridge",
)
OWNER_REJECTION_PATTERN = re.compile("|".join(re.escape(m) for m in REJECTED_OWNER_MESSAGES))


def test_native_owner_bundle(capsys: pytest.CaptureFixture[str]) -> None:
    assert route_cli.main([part for o in route_cli.OWNERS for part in ("--owner", o)]) == 0
    http = yaml.safe_load(capsys.readouterr().out)["http"]
    assert set(http) == {"routers", "services"}
    routes = http["routers"]
    assert set(routes) == {
        "blog-www",
        "monori-frontend",
        "wishlist-native",
        "wishlist-native-frontend",
        "lms-native",
        "format_quorum-web",
        "wiki-root",
        "status-closedStatus",
        "remark42-root",
        "img_proxy-root",
        "umami-root",
        "pr_agent-root",
        "venice-root",
        "status-closedStatusRedirect",
    }
    for router in routes.values():
        assert router["entryPoints"] == ["websecure"]
        assert router["tls"] == {}
        assert router["priority"] == len(router["rule"].encode())


def test_late_owner_drift_does_not_emit_partial_bundle(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        route_cli,
        "owner_render",
        lambda *, owner: [] if owner == "monori" else owner_render(owner=owner),
    )
    assert route_cli.main(["--owner", "blog", "--owner", "monori"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Rejected owner monori (ValueError); no routes emitted.\n"


def test_fixture_service_resolves_to_only_permitted_pod_port() -> None:
    import subprocess
    from pathlib import Path

    chart = Path(__file__).resolve().parents[2] / "deploy/public-web/file-runtime"
    ns = "public-file-fixture-test"
    raw = subprocess.check_output(
        [
            "helm",
            "template",
            "check",
            str(chart),
            "-n",
            ns,
            "--set",
            "enabled=true,disposableFixture=true,nodeName=socrat-4,fixtureSecretName=fixture,routeConfigMapName=routes",
        ]
    )
    docs = {
        d["kind"]: d["spec"]
        for d in yaml.safe_load_all(raw)
        if "spec" in d and d["metadata"]["name"] == "check-file-runtime"
    }
    svc, policy = docs["Service"], docs["NetworkPolicy"]
    template = docs["Deployment"]["template"]
    assert svc["selector"] == template["metadata"]["labels"]
    assert svc["selector"] == policy["podSelector"]["matchLabels"]
    (port,) = svc["ports"]
    (pod_port,) = template["spec"]["containers"][0]["ports"]
    assert svc["type"] == "ClusterIP"
    assert port["port"] == FRONTEND_SERVICE_PORT
    assert port["targetPort"] == pod_port["name"]
    assert pod_port["containerPort"] == FRONTEND_CONTAINER_PORT
    assert policy["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                    "podSelector": {
                        "matchLabels": {"homelab.alchemmist.xyz/public-entry-probe": "true"}
                    },
                }
            ],
            "ports": [{"port": FRONTEND_CONTAINER_PORT, "protocol": "TCP"}],
        }
    ]
    assert policy["egress"] == []
    assert set(policy["policyTypes"]) == {
        "Ingress",
        "Egress",
    }


def test_monori_fixture_egress_is_exact_and_requires_explicit_opt_in() -> None:
    import subprocess
    from pathlib import Path

    chart = Path(__file__).resolve().parents[2] / "deploy/public-web/file-runtime"
    helm = ["helm", "template", "check", str(chart), "-n", "public-file-fixture-test"]
    flags = (
        "enabled=true,disposableFixture=true,nodeName=socrat-4,"
        "fixtureSecretName=fixture,routeConfigMapName=routes"
    )
    for args in (
        ["--set", "monoriFixtureEgress=true"],
        ["--set", flags, "--set-string", "monoriFixtureEgress=false"],
    ):
        assert subprocess.run(helm + args, capture_output=True, check=False).returncode != 0

    def policies(options: str) -> list[dict[str, object]]:
        """Return every NetworkPolicy document the fixture chart renders for the set."""
        rendered: list[dict[str, object]] = [
            doc
            for doc in yaml.safe_load_all(subprocess.check_output([*helm, "--set", options]))
            if isinstance(doc, dict) and doc["kind"] == "NetworkPolicy"
        ]
        return rendered

    off = policies(flags)
    (base,) = [
        p for p in off if isinstance(p["spec"], dict) and "Ingress" in p["spec"]["policyTypes"]
    ]
    (closed,) = [p for p in off if p != base]
    rendered = policies(flags + ",monoriFixtureEgress=true")
    assert len(rendered) == FIXTURE_NETWORK_POLICY_COUNT
    assert base in rendered
    (extra_spec,) = [policy["spec"] for policy in rendered if policy != base]
    (base_spec,) = [p["spec"] for p in rendered if p == base]
    assert isinstance(extra_spec, dict)
    assert isinstance(base_spec, dict)
    assert extra_spec["policyTypes"] == ["Egress"]
    assert extra_spec["podSelector"] == base_spec["podSelector"]
    assert closed["spec"] == {**extra_spec, "egress": []}
    assert closed["metadata"] == next(p["metadata"] for p in rendered if p != base)
    for rule, (ns, labels, ports) in zip(
        extra_spec["egress"],
        [
            ("monori", {"app": "monori"}, [("TCP", 8000)]),
            ("kube-system", {"k8s-app": "kube-dns"}, [("UDP", 53), ("TCP", 53)]),
        ],
        strict=True,
    ):
        assert rule == {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                    "podSelector": {"matchLabels": labels},
                }
            ],
            "ports": [{"protocol": protocol, "port": port} for protocol, port in ports],
        }


def test_owner_deployment_must_match_the_service_namespace() -> None:
    """Verify every owner rejects a Deployment outside its reviewed namespace.

    The wiki-runtime native chart omits namespaces, so owner_render
    itself verifies the Argo destination for it.
    """
    import importlib

    from ci.quality.closed_root_backend import view

    catalog = yaml.safe_load(CATALOG.read_text())
    for owner in route_cli.OWNERS:
        if owner == "status":
            from ci.quality.closed_status_owner import PROXY, owner_objects
            from services.public_entry.routes import status

            objects = owner_objects()
            proxy = next(
                d
                for d in objects
                if d["kind"] == "Deployment" and view(d["metadata"])["name"] == PROXY
            )
            view(proxy["metadata"])["namespace"] = "unreviewed"
            with pytest.raises(ValueError, match="incomplete status policy owner"):
                status.compile_route(objects, catalog)
            continue
        objects = owner_render(owner=owner)
        if owner == "wiki-runtime":
            frontend = next(obj for obj in objects if obj["kind"] == "Deployment")
            view(frontend["metadata"])["namespace"] = "unreviewed"
            from services.public_entry.routes import wiki

            with pytest.raises(ValueError, match="unsupported wiki"):
                wiki.compile_route(objects, catalog)
            continue
        (frontend,) = [
            obj
            for obj in objects
            if obj["kind"] == "Deployment" and view(obj["metadata"])["name"] == owner
        ]
        adapter = importlib.import_module(
            f"services.public_entry.routes.{route_cli.ADAPTERS[owner]}"
        )
        metadata = view(frontend["metadata"])
        for namespace in (None, "unreviewed"):
            if namespace is None:
                del metadata["namespace"]
            else:
                metadata["namespace"] = namespace
            with pytest.raises(ValueError, match=OWNER_REJECTION_PATTERN):
                adapter.compile_route(objects, catalog)


def test_standalone_monori_fixture_has_no_external_route_config_or_implicit_namespace() -> None:
    from services.public_entry.monori_fixture import SITES, render

    for site, node in SITES.items():
        closed = list(yaml.safe_load_all(render(site)))
        opened = list(yaml.safe_load_all(render(site, allow_frontend=True)))
        changes = [(a, b) for a, b in zip(closed, opened, strict=True) if a != b]
        ((before, after),) = changes
        assert before["kind"] == "NetworkPolicy"
        assert before["metadata"] == after["metadata"]
        assert before["spec"]["egress"] == []
        assert len(after["spec"]["egress"]) == FIXTURE_EGRESS_RULE_COUNT
        assert len(closed) == FIXTURE_DOCUMENT_COUNT
        assert all(
            d["metadata"]["namespace"] == "public-file-fixture-monori-" + site for d in closed
        )
        dep = closed[-1]
        assert dep["kind"] == "Deployment"
        pod = dep["spec"]["template"]["spec"]
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": node}
        (cm,) = [d for d in closed if d["kind"] == "ConfigMap" and "routes.yaml" in d["data"]]
        cfg = yaml.safe_load(cm["data"]["routes.yaml"])["http"]
        assert set(cfg["routers"]) == {"monori-frontend"}
        assert any(
            s["configMap"]["name"] == cm["metadata"]["name"]
            for v in pod["volumes"]
            if "projected" in v
            for s in v["projected"]["sources"]
        )


def test_fixture_rejects_an_unqualified_or_foreign_chart_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject chart render output that lacks a namespace or lands in a foreign one.

    The actual Helm owner render is preserved; only the file-runtime
    output changes.
    """
    import subprocess

    from ci.quality.common import command
    from services.public_entry import monori_fixture as fixture

    for namespace in (
        None,
        "other-namespace",
        "empty-doc",
        "missing-policy",
        "duplicate",
        "renamed",
    ):

        def bad_chart(
            argv: list[str], namespace: str | None = namespace
        ) -> subprocess.CompletedProcess[str]:
            """Return the owner render unchanged, or the mutated fixture output."""
            result = command(argv)
            data = result.stdout
            if str(fixture.CHART) not in argv:
                return result
            docs = list(yaml.safe_load_all(data))
            if namespace == "empty-doc":
                docs.append(None)
            elif namespace == "missing-policy":
                docs.remove(next(d for d in docs if d["kind"] == "NetworkPolicy"))
            elif namespace == "duplicate":
                docs.append(docs[0])
            elif namespace == "renamed":
                docs[0]["metadata"]["name"] += "-unexpected"
            elif namespace is None:
                del docs[0]["metadata"]["namespace"]
            else:
                docs[0]["metadata"]["namespace"] = namespace
            return subprocess.CompletedProcess(argv, 0, stdout=yaml.safe_dump_all(docs))

        monkeypatch.setattr(fixture, "command", bad_chart)
        with pytest.raises(ValueError, match="unexpected fixture resource"):
            fixture.render("moscow")
