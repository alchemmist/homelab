"""Check Kueue manager permissions and webhook scope."""

import sys

import yaml

ns = "socrat-compute-canary"
selector = {"matchLabels": {"kubernetes.io/metadata.name": ns}}
counts = []
roles = set()
configs = []
for obj in yaml.safe_load_all(sys.stdin):
    if not obj:
        continue
    if obj["kind"] == "ClusterRole" and any(
        k.startswith("rbac.authorization.k8s.io/aggregate-to-")
        for k in obj["metadata"].get("labels", {})
    ):
        message = "Aggregated role"
        raise ValueError(message)
    kind, name = obj["kind"], obj["metadata"]["name"]
    if kind == "ClusterRole" and name == "kueue-manager-role":
        roles.add(kind)
        for rule in obj["rules"]:
            if (
                set(rule["verbs"]) - {"get", "list", "watch"}
                and rule["apiGroups"] not in (["kueue.x-k8s.io"], ["events.k8s.io"])
                and (
                    not rule.get("resourceNames")
                    or not set(rule["resources"])
                    <= {
                        "customresourcedefinitions",
                        "apiservices",
                        "mutatingwebhookconfigurations",
                        "validatingwebhookconfigurations",
                    }
                )
            ):
                message = "Unrestricted manager write"
                raise ValueError(message)
    if name == "kueue-job-writer":
        if obj["metadata"]["namespace"] != ns:
            message = "Writer outside canary"
            raise ValueError(message)
        roles.add(kind)
        for rule in obj.get("rules", []):
            if rule["apiGroups"] != ["batch"] or not set(rule["resources"]) <= {
                "jobs",
                "jobs/status",
                "jobs/finalizers",
            }:
                message = "Unexpected resource"
                raise ValueError(message)
    if obj["kind"] == "ConfigMap" and "controller_manager_config.yaml" in obj["data"]:
        config = yaml.safe_load(obj["data"]["controller_manager_config.yaml"])
        if (
            config["integrations"]["frameworks"] != ["batch/job"]
            or config["manageJobsWithoutQueueName"] is not False
            or config["managedJobsNamespaceSelector"] != selector
        ):
            message = "Unsafe manager settings"
            raise ValueError(message)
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
if roles != {"Role", "RoleBinding", "ClusterRole"}:
    raise ValueError(roles)
if len(configs) != 1 or sorted(counts) != [(19, 3), (19, 4)]:
    raise ValueError(counts)
print("Verified batch-only manager, 38 scoped hooks and 7 Kueue-only hooks")
