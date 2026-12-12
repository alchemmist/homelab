"""One exact, non-pruning Argo operation per phase of NL writer commissioning."""

import json
import subprocess
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

REVISION = "a1b192b221b4e1dda39e2a4e6280aede749cee80"
APP_UID = "4d0bc631-e401-4a30-8f72-06f3f05b1f3b"
POLICY = [
    ("admissionregistration.k8s.io", kind, "nl-xui-writer")
    for kind in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")
]
DEPLOY = ("apps", "Deployment", "x-ui")


def patch(app: "dict[str, object]", phase: str) -> "list[dict[str, object]]":
    """Use resourceVersion CAS so a new application operation is never overwritten."""
    spec = cast("dict[str, object]", app["spec"])
    source = cast("dict[str, object]", spec["source"])
    sync_policy = cast("dict[str, object]", spec["syncPolicy"])
    meta = cast("dict[str, object]", app["metadata"])
    status = cast("dict[str, object]", app["status"])
    sync = cast("dict[str, object]", status["sync"])
    resources = cast("list[dict[str, object]]", status["resources"])
    sync_policy = cast("dict[str, object]", cast("dict[str, object]", app["spec"])["syncPolicy"])
    pending = {
        (r.get("group", ""), r["kind"], r["name"]) for r in resources if r.get("status") != "Synced"
    }
    if phase not in ("fence", "replace"):
        refusal = "Unknown commissioning phase"
        raise ValueError(refusal)
    fence_allowed = {*POLICY, DEPLOY}
    allowed = fence_allowed if phase == "fence" else {DEPLOY}
    if not (
        meta["uid"] == APP_UID
        and meta["namespace"] == "argocd"
        and meta["name"] == "x-ui"
        and not app.get("operation")
        and "automated" not in sync_policy
        and not status.get("conditions")
        and cast("dict[str, object]", status["operationState"])["phase"] == "Succeeded"
        and cast("dict[str, object]", status["health"])["status"] == "Healthy"
        and source
        == {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": REVISION,
            "path": "charts/x-ui",
            "helm": {
                "parameters": [],
                "releaseName": "x-ui",
                "valueFiles": ["values-first-writer.yaml"],
            },
        }
        and sync["revision"] == REVISION
        and sync["status"] == "OutOfSync"
        and pending == allowed
        and cast("dict[str, object]", app["spec"])["destination"]
        == {"namespace": "x-ui", "server": "https://kubernetes.default.svc"}
    ):
        refusal = "Unexpected Argo target, operation or resource drift"
        raise RuntimeError(refusal)
    subset = POLICY if phase == "fence" else [DEPLOY]
    op = {
        "sync": {
            "revision": REVISION,
            "prune": False,
            "resources": [
                dict(
                    group=g,
                    kind=k,
                    name=n,
                    **({"namespace": "x-ui"} if k == "Deployment" else {}),
                )
                for g, k, n in subset
            ],
        }
    }
    return [
        {"op": "test", "path": "/metadata/uid", "value": APP_UID},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": meta["resourceVersion"],
        },
        {"op": "add", "path": "/operation", "value": op},
    ]


def submit(
    k: "list[str]",
    phase: str,
    session: "subprocess.Popen[bytes]",
    authorize: "Callable[[], object]",
    *,
    preview: bool = False,
) -> None:
    """No retry after a conflict, timeout or unknown result; preview is API dry-run."""
    cmd = [*k, "-n", "argocd"]
    app = cast(
        "dict[str, object]",
        json.loads(
            subprocess.check_output(
                [*cmd, "get", "application.argoproj.io", "x-ui", "-o", "json"], timeout=5
            )
        ),
    )
    ops = patch(app, phase)
    if not preview:
        authorize()
        if session.poll() is not None:
            refusal = "Lost commissioning claim"
            raise RuntimeError(refusal)
    args = [
        *cmd,
        "patch",
        "application.argoproj.io",
        "x-ui",
        "--type=json",
        "-p",
        json.dumps(ops),
        "-o",
        "name",
    ]
    if preview:
        args.append("--dry-run=server")
    subprocess.run(args, check=True, timeout=5, stdout=subprocess.DEVNULL)
