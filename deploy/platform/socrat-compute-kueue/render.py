import sys

import yaml

removed = 0
for obj in yaml.safe_load_all(sys.stdin):
    if not obj:
        continue
    if obj["kind"] == "ClusterRole":
        labels = obj["metadata"].get("labels", {})
        for name in list(labels):
            if name.startswith("rbac.authorization.k8s.io/aggregate-to-"):
                del labels[name]
                removed += 1
    yaml.safe_dump(obj, sys.stdout, explicit_start=True, sort_keys=False)
if removed != 72:
    raise ValueError("Unexpected role aggregation footprint")
