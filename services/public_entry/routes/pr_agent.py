"""File-provider translation of the reviewed PR Agent owner; no discovery or grants."""

from ci.quality.closed_root_owners import ROOTS, eligible

OWNER_DRIFT = "Unreviewed PR Agent owner inputs"
IDENTITY_DRIFT = "Unreviewed PR Agent owner identity"
MALFORMED = "Malformed PR Agent owner inputs"


def compile_route(objects: list[dict], catalog: dict) -> dict:
    """Preserve the native root Prefix (all methods) and exact Service owner.

    The admission helper also pins the Deployment and excludes the redelivery
    CronJob from the Service selector. TLS material remains externally owned.
    """
    try:
        accepted = eligible(objects, catalog, owner="pr-agent")
        if not accepted:
            raise ValueError(OWNER_DRIFT)
        # Only the redelivery ConfigMap inherits the verified release destination.
        # A moved job is not the reviewed job excluded from the Service selector.
        for obj in objects:
            meta = obj["metadata"]
            if (
                "deletionTimestamp" in meta
                or meta.get("namespace", "pr-agent" if obj["kind"] == "ConfigMap" else None)
                != "pr-agent"
            ):
                raise ValueError(IDENTITY_DRIFT)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError(MALFORMED) from exc
    host = ROOTS["pr-agent"][2]
    rule = f"Host(`{host}`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "pr_agent-root": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "rule": rule,
                    "priority": len(rule.encode()),
                    "service": "pr_agent-native",
                }
            },
            "services": {
                "pr_agent-native": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [{"url": "http://pr-agent.pr-agent.svc.cluster.local:80"}],
                    }
                }
            },
        }
    }
