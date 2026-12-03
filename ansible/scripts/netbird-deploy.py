#!/usr/bin/env python3
"""Guarded NetBird control-plane check, plan, and apply.

Does not sync Argo CD, edit the Traefik chart, deploy routing peers, or grant
overlay access. Repo inputs are blocked until separate reviews are true.
"""

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Literal, cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("netbird_pilot", ROOT / "scripts/netbird-pilot.py")
if SPEC is None or SPEC.loader is None:
    msg = "netbird-pilot module missing or unloadable"
    raise RuntimeError(msg)
nb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nb)
CONFIRM = "apply-netbird-control-plane"
FORBIDDEN_KINDS = {
    "Secret",
    "Application",
    "DaemonSet",
    "ClusterRole",
    "ClusterRoleBinding",
    "IngressRoute",
}

type _JSON = dict[str, object]
type _Stage = Literal["internal", "edge"]


def child(doc: _JSON, key: str) -> _JSON:
    """Return one nested JSON object, refusing a value of another shape."""
    value = doc[key]
    if not isinstance(value, dict):
        msg = f"{key} is not a JSON object"
        raise TypeError(msg)
    return cast("_JSON", value)


def strings(value: object) -> list[str]:
    """Return a JSON array as a list of strings, refusing a value of another shape."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        msg = "expected a JSON array of strings"
        raise TypeError(msg)
    return cast("list[str]", value)


def audited_sources(audit: _JSON) -> list[str]:
    """Validate the audited CIDRs before either reporting or rendering."""
    try:
        sources = strings(audit.get("port_forward_cidrs"))
    except TypeError as exc:
        msg = "port-forward sources required: expected an array of strings"
        raise ValueError(msg) from exc
    return nb.port_forward_sources(sources)


def rows(value: object) -> list[_JSON]:
    """Return a JSON array as a list of objects, refusing a value of another shape."""
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        msg = "expected a JSON array of objects"
        raise TypeError(msg)
    return cast("list[_JSON]", value)


def load_json(path: Path) -> _JSON:
    """Parse a JSON document from disk."""
    document: _JSON = json.loads(Path(path).read_text())
    return document


def assert_candidates(candidates: _JSON) -> None:
    """Repo candidate marks are not approval. verified must stay false."""
    nb.require(
        child(candidates, "management_fqdn")["value"] == "netbird.socrat.alchemmist.xyz",
        "approved FQDN missing",
    )
    nb.require(
        child(candidates, "management_fqdn")["approved"] is True, "FQDN approval missing"
    )
    nb.require(
        child(candidates, "management_fqdn")["dns_tls_verified"] is False,
        "DNS/TLS was not verified",
    )
    nb.require(
        child(candidates, "authentik_oidc")["approved"] is True
        and child(candidates, "authentik_oidc")["configured"] is False,
        "Authentik approval must stay distinct from a configured connector",
    )
    nb.require(
        child(candidates, "authentik_oidc")["groups_claim_verified"] is False,
        "Authentik groups claim was marked verified",
    )
    nb.require(
        child(candidates, "ingress_class")["value"] == "traefik"
        and child(candidates, "ingress_class")["verified"] is False,
        "ingress class candidate was marked verified",
    )
    nb.require(
        child(candidates, "storage_class")["value"] == "local-path"
        and child(candidates, "storage_class")["verified"] is False,
        "storage class candidate was marked verified",
    )
    resources = child(candidates, "resources")
    nb.require(
        child(resources, "private_grafana")["deployable"] is False,
        "Grafana must not be deployable",
    )
    nb.require(
        child(resources, "socrat_2_openssh")["deployable"] is False,
        "socrat-2 SSH must not be deployable",
    )
    nb.require(
        candidates["pilot_users"] == ["owner", "tim"],
        "pilot users must stay owner and tim",
    )
    routers = child(candidates, "routers")
    nb.require(routers["required"] == 1, "SSH has one routing peer")
    nb.require(routers.get("ha") is False, "route HA is false")
    nb.require(
        routers.get("ssh_routing_peer") == "socrat-0",
        "SSH routing peer must be socrat-0",
    )
    nb.require(routers.get("socrat_2_is_router") is False, "socrat-2 is not a routing peer")
    nb.require(routers.get("grafana_route_ha") is False, "Grafana listeners are not route HA")
    nb.require(routers["placement_resolved"] is False, "router placement is unresolved")
    nb.require(
        routers["mode"] == "existing-node",
        "router mode must stay the existing-node candidate",
    )
    nb.require(
        routers["existing_node_router_mode_reviewed"] is False,
        "existing-node router review was marked done without evidence",
    )
    nb.require(routers["new_machines_approved"] is False, "new machines were not approved")


def scope_matches_chart(chart: _JSON, delta: _JSON) -> _JSON:
    """Summarize the chart's CRD watch scopes for the given Helm delta."""
    watched = strings(chart["watchNamespaces"])
    crd = strings(child(chart, "kubernetesCRD")["namespaces"])
    return {
        "watch_namespaces": watched,
        "netbird_edge_watched": "netbird-edge" in watched,
        "netbird_pilot_watched": "netbird-pilot" in watched,
        "crd_namespaces": crd,
        "crd_label": child(chart, "kubernetesCRD")["labelSelector"],
        "delta_applied": False,
        "would_add": delta["add_watch_namespace"],
        "argo_automated_self_heal": delta["argo_automated_self_heal"],
    }


def report(
    inputs: _JSON, candidates: _JSON, audit: _JSON, chart: _JSON, delta: _JSON
) -> _JSON:
    """Keep internal bootstrap and edge publication as separate gates.

    UDP 3478 not listening is the preexisting state. Requiring it before apply is
    circular, because nothing is published to bind it. A listener that is already
    present blocks edge publication only.
    """
    assert_candidates(candidates)
    scope = scope_matches_chart(chart, delta)
    internal_blockers = []
    edge_blockers = []
    try:
        nb.validate_internal(inputs)
    except ValueError as exc:
        internal_blockers.append(str(exc))
    try:
        nb.validate_control_plane(inputs)
    except ValueError as exc:
        edge_blockers.append(str(exc))
    if audit.get("kubectl_api_read") is not True:
        message = "kubectl API was not read: " + str(audit.get("kubectl_blocker") or "no read")
        internal_blockers.append(message)
        edge_blockers.append(message)
    try:
        audited_sources(audit)
    except ValueError as exc:
        internal_blockers.append(str(exc))
    udp_listening = audit.get("udp_3478_listening") is True
    if udp_listening:
        edge_blockers.append(
            "UDP 3478 already has a preexisting listener. Edge publication must not bind STUN"
            " on top of it"
        )
    if (
        audit.get("traefik_watches_netbird_edge") is not True
        or scope["netbird_edge_watched"] is not True
    ):
        edge_blockers.append(
            "Traefik ingress watch does not include netbird-edge, so the rendered Ingress is inert"
        )
    if audit.get("traefik_watches_netbird_pilot") is True or scope["netbird_pilot_watched"]:
        message = "Traefik must not watch netbird-pilot; that Role can read the runtime secret"
        internal_blockers.append(message)
        edge_blockers.append(message)
    if (
        audit.get("traefik_allow_cross_namespace") is not False
        or audit.get("traefik_allow_external_name") is not False
    ):
        message = "Traefik cross-namespace or ExternalName bypass is enabled"
        internal_blockers.append(message)
        edge_blockers.append(message)
    if delta.get("applied") is not False or delta.get("verified") is not False:
        edge_blockers.append("Traefik scope delta must stay unapplied and unverified in git")
    resources = child(candidates, "resources")
    network_blockers = [
        child(resources, "private_grafana")["reason"],
        child(resources, "socrat_2_openssh")["reason"],
        "SSH has one routing peer, socrat-0. socrat-2 is not a second router and Grafana is not"
        " route HA. Existing-node placement is unresolved and this control plane does not generate"
        " host routers.",
        "Authentik OIDC is approved and not configured. localAuthDisabled cannot be true on first"
        " boot.",
        "Authentik groups claim is not verified.",
        "v0.82.0 simplified config cannot disable the Default allow-all policy. Delete it before"
        " any enrollment.",
        "Owner signup password is not reachable on the public forwarder. /api/setup stays denied"
        " except loopback.",
    ]
    return {
        "apply_allowed": not edge_blockers,
        "internal_apply_allowed": not internal_blockers,
        "edge_apply_allowed": not edge_blockers,
        "network_grant_allowed": False,
        "approved_fqdn": child(candidates, "management_fqdn")["value"],
        "pilot_users": candidates["pilot_users"],
        "management_ha": False,
        "udp_3478_preexisting": udp_listening,
        "udp_3478_required_before_internal_apply": False,
        "apply_blockers": internal_blockers + edge_blockers,
        "internal_blockers": internal_blockers,
        "edge_blockers": edge_blockers,
        "network_blockers": network_blockers,
        "scope": scope,
    }


def assert_safe_manifests(docs: list[_JSON], publication: str = "internal") -> None:
    """Assert that internal publication omits Service, Ingress, and NodePort; edge may add them."""
    nb.require(publication in ("internal", "edge"), "publication invalid")
    namespaces = set()
    runtime_refs = []
    kinds = set()
    for doc in docs:
        kind = doc.get("kind")
        kinds.add(kind)
        nb.require(kind not in FORBIDDEN_KINDS, "forbidden manifest kind")
        if publication == "internal":
            nb.require(
                kind not in {"Service", "Ingress"},
                "internal apply has no Service or Ingress",
            )
        metadata = child(doc, "metadata")
        name = metadata["name"]
        namespace = metadata.get("namespace")
        if kind == "Namespace":
            namespaces.add(name)
        else:
            allowed = {nb.NS} if publication == "internal" else {nb.NS, nb.EDGE}
            nb.require(namespace in allowed, "unexpected namespace")
        blob = json.dumps(doc)
        for banned in [
            "hostNetwork",
            "hostPort",
            "NB_SETUP_PAT",
            "client_secret",
            "BEGIN ",
            "wg-socrat",
            "syncPolicy",
        ]:
            nb.require(banned not in blob, "unsafe manifest field")
        if publication == "internal":
            nb.require(
                "NodePort" not in blob and "nodePort" not in blob,
                "NodePort is an edge publication",
            )
        if "netbird-runtime" in blob:
            runtime_refs.append(namespace)
    if publication == "internal":
        nb.require(namespaces == {nb.NS}, "internal namespace mismatch")
        nb.require("NetworkPolicy" in kinds, "signup isolation required")
    else:
        nb.require(namespaces == {nb.NS, nb.EDGE}, "control plane namespaces mismatch")
    nb.require(runtime_refs == [nb.NS], "runtime secret reference must stay in netbird-pilot")


def plan_document(manifest: Path) -> _JSON:
    """Describe the annotated apply plan for a rendered manifest document."""
    return {
        "manifest": manifest.name,
        "argo_sync": False,
        "routers": False,
        "network_grant": False,
        "secrets_in_manifest": False,
        "management_ha": False,
        "stun_advertised_port": nb.STUN_PORT,
        "stun_node_port_is_not_the_advertised_port": True,
        "apply_requires": ["--context", "--confirm-apply " + CONFIRM],
        "kubectl": [
            "kubectl",
            "--context",
            "<explicit>",
            "apply",
            "--server-side",
            "--field-manager",
            "netbird-control-plane",
            "-f",
            manifest.name,
        ],
    }


def render_publication(inputs: _JSON, out: Path, stage: str, audit: _JSON) -> None:
    """Render and validate the control plane into the requested publication stage."""
    if stage == "internal":
        nb.render_control_plane(
            inputs, out, audited_sources(audit)
        )
        return
    nb.validate_control_plane(inputs)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (out / "management.yaml").open("w") as handle:
        yaml.safe_dump_all(nb.manifests(inputs, "edge"), handle, sort_keys=False)


def apply_argv(manifest: Path, context: object, publication: _Stage = "internal") -> list[str]:
    """Validate the rendered manifest and return the explicit kubectl apply command."""
    nb.require(
        nb.text(context) and context not in {"", "current", "default"},
        "explicit kubectl context required",
    )
    nb.require(manifest.is_file(), "rendered manifest required")
    nb.require(
        not manifest.resolve().is_relative_to(ROOT),
        "manifest must stay outside the worktree",
    )
    docs = rows(list(yaml.safe_load_all(manifest.read_text())))
    assert_safe_manifests(docs, publication)
    return [
        "kubectl",
        "--context",
        cast("str", context),
        "apply",
        "--server-side",
        "--field-manager",
        "netbird-control-plane",
        "-f",
        str(manifest),
    ]


def main() -> None:
    """Dispatch the requested check, plan, apply, or scope command."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["check", "plan", "apply", "scope"])
    p.add_argument("--inputs", type=Path, default=ROOT / "deploy/netbird/pilot.inputs.json")
    p.add_argument("--candidates", type=Path, default=ROOT / "deploy/netbird/candidates.json")
    p.add_argument("--audit", type=Path, default=ROOT / "deploy/netbird/runtime-audit.json")
    p.add_argument("--out", type=Path)
    p.add_argument("--stage", choices=["internal", "edge"])
    p.add_argument("--context")
    p.add_argument("--confirm-apply", default="")
    p.add_argument("--print-only", action="store_true")
    a = p.parse_args()
    nb.require(
        a.command != "apply",
        "Deployments are exclusively managed by root -> netbird Argo CD; commit chart/values",
    )
    candidates = load_json(a.candidates)
    audit = load_json(a.audit)
    chart = cast("_JSON", yaml.safe_load((ROOT / "charts/traefik-edge/values.yaml").read_text()))
    delta = load_json(ROOT / "deploy/netbird/traefik-scope-delta.json")
    if a.command == "scope":
        print(json.dumps(scope_matches_chart(chart, delta), indent=2))
        print("Chart was not modified")
        return
    inputs = load_json(a.inputs)
    status = report(inputs, candidates, audit, chart, delta)
    if a.command == "check":
        print(json.dumps(status, indent=2))
        allowed = {
            "internal": status["internal_apply_allowed"],
            "edge": status["edge_apply_allowed"],
        }.get(a.stage)
        if allowed is not True:
            msg = "control plane apply is blocked"
            raise ValueError(msg)
        return
    stage = cast("_Stage", a.stage)
    nb.require(stage in ("internal", "edge"), "stage required")
    nb.require(
        status["internal_apply_allowed" if stage == "internal" else "edge_apply_allowed"],
        stage + " apply is blocked",
    )
    nb.require(a.out is not None, "--out required")
    out = cast("Path", a.out)
    nb.require(
        not out.resolve().is_relative_to(ROOT),
        "--out must be outside the Git worktree",
    )
    render_publication(inputs, out, stage, audit)
    manifest = out / "management.yaml"
    nb.dump(out / "plan.json", plan_document(manifest))
    if a.command == "plan":
        print("Plan written; kubectl was not run and Argo was not synced")
        return
    nb.require(a.confirm_apply == CONFIRM, "apply confirmation phrase mismatch")
    argv = apply_argv(manifest, a.context, stage)
    if a.print_only:
        print(json.dumps({"argv": argv, "executed": False}))
        return
    subprocess.run(argv, check=True)
    print("Control plane apply finished; no router and no Argo sync")


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        subprocess.CalledProcessError,
    ) as exc:
        print(
            "BLOCKED: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__),
            file=sys.stderr,
        )
        sys.exit(2)
