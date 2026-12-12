"""Exact scheduling contract for portable home workloads."""


def home_affinity() -> dict[str, object]:
    """Allow only the two home nodes, preferring socrat-0."""

    def term(*nodes: str) -> dict[str, object]:
        return {
            "matchExpressions": [
                {
                    "key": "kubernetes.io/hostname",
                    "operator": "In",
                    "values": list(nodes),
                }
            ]
        }

    return {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [term("socrat-0", "socrat-1")]
            },
            "preferredDuringSchedulingIgnoredDuringExecution": [
                {"weight": 100, "preference": term("socrat-0")}
            ],
        }
    }


def local_scrape_affinity() -> dict[str, object]:
    """Keep the large kube-state-metrics scrape on the collector node.

    c967454a8 reviewed the collector-local scrape placement: the three
    portable home nodes are admissible and socrat-5, which runs the
    collector and the shadow query fleet, is preferred.
    """

    def term(*nodes: str) -> dict[str, object]:
        return {
            "matchExpressions": [
                {
                    "key": "kubernetes.io/hostname",
                    "operator": "In",
                    "values": list(nodes),
                }
            ]
        }

    return {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [term("socrat-5", "socrat-0", "socrat-1")]
            },
            "preferredDuringSchedulingIgnoredDuringExecution": [
                {"weight": 100, "preference": term("socrat-5")}
            ],
        }
    }
