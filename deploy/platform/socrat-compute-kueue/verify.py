import sys

import yaml

ns = "socrat-compute-canary"
selector = {"matchLabels": {"kubernetes.io/metadata.name": ns}}
counts = []
configs = []
for obj in yaml.safe_load_all(sys.stdin):
    if not obj:
        continue
    if obj["kind"] == "ClusterRole" and any(
        k.startswith("rbac.authorization.k8s.io/aggregate-to-")
        for k in obj["metadata"].get("labels", {})
    ):
        raise ValueError("Aggregated role")
    if obj["kind"] == "ConfigMap" and "controller_manager_config.yaml" in obj["data"]:
        config = yaml.safe_load(obj["data"]["controller_manager_config.yaml"])
        if (
            config["integrations"]["frameworks"] != ["batch/job"]
            or config["manageJobsWithoutQueueName"] is not False
            or config["managedJobsNamespaceSelector"] != selector
        ):
            raise ValueError("Unsafe manager settings")
        configs.append(config)
    if "webhooks" in obj:
        scoped = 0
        for hook in obj["webhooks"]:
            if hook.get("namespaceSelector") == selector:
                scoped += 1
                continue
            for rule in hook["rules"]:
                if rule["apiGroups"] != ["kueue.x-k8s.io"] or not set(
                    rule["resources"]
                ) <= {
                    "clusterqueues",
                    "cohorts",
                    "resourceflavors",
                    "workloads",
                    "workloads/status",
                }:
                    raise ValueError(hook["name"])
        counts.append((scoped, len(obj["webhooks"]) - scoped))
if len(configs) != 1 or sorted(counts) != [(19, 3), (19, 4)]:
    raise ValueError(counts)
print("Verified batch-only manager, 38 scoped hooks and 7 Kueue-only hooks")
