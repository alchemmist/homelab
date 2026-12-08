"""A release opts in one existing ordinary route, never its replacement hostname."""

import subprocess
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
LABEL = "homelab.alchemmist.xyz/public-web"
OIDC_NAME = "openhands-oidc"
OIDC_PORT = 4180


def _child(holder: dict[str, object], key: str) -> dict[str, object]:
    """Return one nested mapping from a rendered helm document."""
    return cast("dict[str, object]", holder[key])


def _kids(holder: dict[str, object], key: str) -> list[dict[str, object]]:
    """Return one nested list of mappings from a rendered helm document."""
    return cast("list[dict[str, object]]", holder[key])


@pytest.mark.parametrize(
    ("app", "field", "replacement"),
    [
        ("schoolbot", "ingress.host", "bot.sch1357.ru"),
        ("monori", "host", "private.invalid"),
    ],
)
def test_owner_opt_in_changes_only_one_ingress_label(
    app: str, field: str, replacement: str
) -> None:
    def render(*options: str, release: bool = True) -> list[dict[str, object]]:
        args = ["helm", "template", app, str(ROOT / "charts" / app), "-n", app]
        if release:
            args += ["-f", str(ROOT / "deploy" / app / "values.yaml")]
        return cast(
            "list[dict[str, object]]",
            list(yaml.safe_load_all(subprocess.check_output(args + list(options), text=True))),
        )

    def ingress(docs: list[dict[str, object]]) -> dict[str, object]:
        (row,) = [r for r in docs if r and r["kind"] == "Ingress"]
        return row

    active = render()
    owner = ingress(active)
    spec = _child(owner, "spec")
    (host,) = [str(r["host"]) for r in _kids(spec, "rules")]
    catalog = cast(
        "dict[str, dict[str, object]]",
        yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text())["hosts"],
    )[app]
    release_values = yaml.safe_load((ROOT / "deploy" / app / "values.yaml").read_text())
    assert release_values["publicWebHost"] == host
    assert cast("dict[str, object]", catalog[host]).get("route", "web") == "web"
    assert cast("list[str]", _kids(spec, "tls")[0]["hosts"]) == [host]
    expected = render("--set-string", "publicWebHost=")
    labels = cast(
        "dict[str, object]",
        _child(ingress(expected), "metadata").setdefault("labels", {}),
    )
    assert LABEL not in labels
    labels[LABEL] = "true"
    assert active == expected
    replaced = render("--set-string", f"{field}={replacement}")
    changed = _child(ingress(replaced), "spec")
    assert [r["host"] for r in _kids(changed, "rules")] == [replacement]
    assert cast("list[str]", _kids(changed, "tls")[0]["hosts"]) == [replacement]
    for docs in [replaced, render(release=False)]:
        assert LABEL not in cast(
            "dict[str, object]", _child(ingress(docs), "metadata").get("labels", {})
        )


def test_openhands_selects_the_oidc_proxy_not_the_native_ingress() -> None:
    """Check the protected OIDC frontdoor stays the only reachable ingress.

    With prune disabled, even turning off OIDC must overwrite
    the previous grant.
    """
    app_doc = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / "deploy/argocd/apps/openhands.yaml").read_text()),
    )
    spec = _child(app_doc, "spec")
    src = _child(spec, "source")
    chart = ROOT / cast("str", src["path"])
    helm = _child(src, "helm")
    args = [
        "helm",
        "template",
        cast("str", helm["releaseName"]),
        str(chart),
        "-n",
        cast("str", _child(spec, "destination")["namespace"]),
    ]
    for file in cast("list[str]", helm["valueFiles"]):
        args.extend(["-f", str(chart / file)])

    def run(*opts: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(args + list(opts), capture_output=True, text=True, check=False)

    def rejects(options: list[str], marker: str) -> None:
        result = run(*options)
        assert bool(result.returncode)
        assert marker in result.stderr

    def render(*opts: str) -> list[dict[str, object]]:
        result = run(*opts)
        assert result.returncode == 0
        return [r for r in yaml.safe_load_all(result.stdout) if r]

    def owner(docs: list[dict[str, object]]) -> dict[str, object]:
        (ing,) = [r for r in docs if r["kind"] == "Ingress"]
        return ing

    selected = render()
    ing = owner(selected)
    metadata = _child(ing, "metadata")
    assert metadata["namespace"] == "identity"
    assert metadata["name"] == OIDC_NAME
    (rule,) = _kids(_child(ing, "spec"), "rules")
    (route,) = _kids(_child(rule, "http"), "paths")
    assert rule["host"] == "openhands.socrat.alchemmist.xyz"
    assert route == {
        "path": "/",
        "pathType": "Prefix",
        "backend": {"service": {"name": OIDC_NAME, "port": {"number": OIDC_PORT}}},
    }
    assert metadata.pop("labels") == {LABEL: "true"}
    ann = _child(metadata, "annotations")
    assert all(
        ann["traefik.ingress.kubernetes.io/router.observability." + field] == "false"
        for field in ("accesslogs", "tracing")
    )
    for pin in ["", "other.invalid"]:
        assert render("--set-string", "oidc.publicWebHost=" + pin) == selected
    rejects(["--set", "ingress.enabled=true"], "native unprotected ingress")

    peer_opts = ("--set", "oidc.allowPublicEntryPeer=true")
    assert render("--set", "oidc.allowPublicEntryPeer=false") == render()
    permitted = render(*peer_opts)
    (policy,) = [
        d
        for d in permitted
        if d["kind"] == "NetworkPolicy"
        and _child(d, "metadata").get("namespace") == "identity"
        and _child(d, "metadata")["name"] == "openhands-oidc-public-entry"
    ]
    assert _child(policy, "spec")["podSelector"] == {"matchLabels": {"app": OIDC_NAME}}
    (incoming,) = _kids(_child(policy, "spec"), "ingress")
    assert incoming["ports"] == [{"port": OIDC_PORT, "protocol": "TCP"}]
    assert _child(policy, "spec")["policyTypes"] == ["Ingress"]
    (peer,) = _kids(incoming, "from")
    assert peer == {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "public-entry"}},
        "podSelector": {"matchLabels": {"homelab.alchemmist.xyz/public-entry-controller": "true"}},
    }
    _child(policy, "spec")["ingress"] = []
    assert permitted == render()
    rejects(
        [*list(peer_opts), "--set", "oidc.enabled=false"],
        "requires the protected OIDC frontdoor",
    )
    disabled = render(*peer_opts, "--set", "oidc.enabled=false", "--set-json", "config.extraEnv=[]")
    assert policy in disabled
    assert not any(d["kind"] == "Ingress" for d in disabled)
    for value in ("true", "false"):
        rejects(
            ["--set-string", "oidc.allowPublicEntryPeer=" + value],
            "must be boolean",
        )
    rejects(
        [*list(peer_opts), "--set-string", "oidc.publicWebHost=other.invalid"],
        "requires the selected OIDC hostname",
    )
