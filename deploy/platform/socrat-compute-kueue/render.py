import sys

import yaml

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
            for rule in obj["rules"]:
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
if removed != 72:
    raise ValueError("Unexpected role aggregation footprint")

if len(jobs) != 2:
    raise ValueError("Unexpected batch rules")
for obj in [
    dict(apiVersion=rbac + "/v1", kind="Role", metadata=meta, rules=jobs),
    dict(
        apiVersion=rbac + "/v1",
        kind="RoleBinding",
        metadata=meta,
        subjects=[
            dict(
                kind="ServiceAccount",
                name="kueue-controller-manager",
                namespace="kueue-system",
            )
        ],
        roleRef=dict(apiGroup=rbac, kind="Role", name=meta["name"]),
    ),
]:
    yaml.safe_dump(obj, sys.stdout, explicit_start=True, sort_keys=False)
