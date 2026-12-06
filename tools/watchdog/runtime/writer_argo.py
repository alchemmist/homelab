"""One exact, non-pruning Argo operation per phase of NL writer commissioning."""

import json
import subprocess

REVISION = "a1c192b221b4e1dda39e2a4e6280aede749cee80"
APP_UID = "4d0bc631-e401-4a30-8f72-06f3f05b1f3b"
POLICY = [
    ("admissionregistration.k8s.io", kind, "nl-xui-writer")
    for kind in ("ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding")
]
DEPLOY = ("apps", "Deployment", "x-ui")


def patch(app, phase):
    """Use resourceVersion CAS so a new application operation is never overwritten."""
    src = app["spec"]["source"]
    meta = app["metadata"]
    status = app["status"]
    sync = status["sync"]
    resources = status["resources"]
    pending = {
        (r.get("group", ""), r["kind"], r["name"])
        for r in resources
        if r.get("status") != "Synced"
    }
    if phase not in ("fence", "replace"):
        raise ValueError("Unknown commissioning phase")
    allowed = set(POLICY + [DEPLOY]) if phase == "fence" else {DEPLOY}
    if not (
        meta["uid"] == APP_UID
        and meta["namespace"] == "argocd"
        and meta["name"] == "x-ui"
        and not app.get("operation")
        and "automated" not in app["spec"]["syncPolicy"]
        and not status.get("conditions")
        and status["operationState"]["phase"] == "Succeeded"
        and status["health"]["status"] == "Healthy"
        and src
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
        and app["spec"]["destination"]
        == {"namespace": "x-ui", "server": "https://kubernetes.default.svc"}
    ):
        raise RuntimeError("Unexpected Argo target, operation or resource drift")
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


def submit(k, phase, session, authorize, *, preview=False):
    """No retry after a conflict, timeout or unknown result; preview is API dry-run."""
    cmd = [*k, "-n", "argocd"]
    app = json.loads(
        subprocess.check_output(
            [*cmd, "get", "application.argoproj.io", "x-ui", "-o", "json"], timeout=5
        )
    )
    ops = patch(app, phase)
    if not preview:
        authorize()
        if session.poll() is not None:
            raise RuntimeError("Lost commissioning claim")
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
