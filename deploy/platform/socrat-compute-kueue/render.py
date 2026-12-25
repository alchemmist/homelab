"""Restrict Kueue job writes to the canary namespace."""

import sys

import yaml

EXPECTED_LABELS = 72
EXPECTED_BATCH_RULES = 2
removed = 0
jobs = []
read = {"get", "list", "watch"}
meta = {"name": "kueue-job-writer", "namespace": "socrat-compute-canary"}
rbac = "rbac.authorization.k8s.io"

for obj in yaml.safe_load_all(sys.stdin):
    if not obj:
        continue
    if obj["kind"] == "ClusterRole":
        if obj["metadata"]["name"] == "kueue-manager-role":
            rules = []
            for original in obj["rules"]:
                rule = original
                (group,) = rule["apiGroups"]
                if group == "batch":
                    jobs.append(rule)
                if group not in ("kueue.x-k8s.io", "events.k8s.io") and not rule.get(
                    "resourceNames"
                ):
                    rule = dict(rule, verbs=sorted(read.intersection(rule["verbs"])))
                if rule["verbs"]:
                    rules.append(rule)
            obj["rules"] = rules
        labels = obj["metadata"].get("labels", {})
        for name in list(labels):
            if name.startswith("rbac.authorization.k8s.io/aggregate-to-"):
                del labels[name]
                removed += 1
    yaml.safe_dump(obj, sys.stdout, explicit_start=True, sort_keys=False)
if removed != EXPECTED_LABELS:
    message = "Unexpected role aggregation footprint"
    raise ValueError(message)

if len(jobs) != EXPECTED_BATCH_RULES:
    message = "Unexpected batch rules"
    raise ValueError(message)
for obj in [
    {"apiVersion": rbac + "/v1", "kind": "Role", "metadata": meta, "rules": jobs},
    {
        "apiVersion": rbac + "/v1",
        "kind": "RoleBinding",
        "metadata": meta,
        "subjects": [
            {
                "kind": "ServiceAccount",
                "name": "kueue-controller-manager",
                "namespace": "kueue-system",
            }
        ],
        "roleRef": {"apiGroup": rbac, "kind": "Role", "name": meta["name"]},
    },
]:
    yaml.safe_dump(obj, sys.stdout, explicit_start=True, sort_keys=False)
