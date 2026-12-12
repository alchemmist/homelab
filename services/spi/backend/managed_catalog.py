"""Fixed, bounded workstreams: topic routing is never a shared-root-cause claim."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from services.spi.backend.core import Failure
else:
    from core import Failure

MAX_OPEN_TOPICS = 20
TOPIC_TITLE_MAX = 160


class GitHubApi(Protocol):
    """Read surface of the sealed legacy GitHub adapter."""

    def request(self, method: str, path: str, body: object = None) -> dict[str, object]:
        """Call the GitHub REST surface with the reviewed timeouts."""
        ...


def _policy_object(value: object) -> dict[str, object]:
    """Reject non-object JSON before inspecting catalog fields."""
    if not isinstance(value, dict):
        msg = "INVALID_CATALOG_POLICY"
        raise Failure(msg)
    return value


class ManagedCatalog:
    """The reviewed fixed routing table; every topic alias is bound to one durable issue."""

    def __init__(self, policy: object = None) -> None:
        """Load and fully validate the sealed policy (or the shipped default)."""
        self.policy = _policy_object(
            copy.deepcopy(policy)
            if policy is not None
            else json.loads(Path(__file__).with_suffix(".json").read_text())
        )
        p: dict[str, object] = self.policy
        if (
            type(p.get("version")) is not int
            or p.get("version") != 1
            or p.get("max_open") != MAX_OPEN_TOPICS
            or p.get("automatic_create") is not False
        ):
            msg = "INVALID_CATALOG_POLICY"
            raise Failure(msg)
        topics = _policy_object(p.get("topics"))
        self.topics = {key: _policy_object(topic) for key, topic in topics.items()}
        expected = {
            "registry",
            "observability",
            "spi",
            "capacity",
            "review",
            "memory",
            "notifications",
            "lms",
            "harbor",
            "prometheus",
            "probes",
            "calendar",
            "n8n",
            "kuma",
            "network",
            "storage",
            "node",
            "imgproxy",
            "observer",
            "metricsapi",
        }
        if set(self.topics) != expected:
            msg = "INVALID_CATALOG_POLICY"
            raise Failure(msg)
        if (
            not 1 <= len(self.topics) <= MAX_OPEN_TOPICS
            or not {
                "review",
                "probes",
                "spi",
            }
            <= self.topics.keys()
        ):
            msg = "INVALID_CATALOG_POLICY"
            raise Failure(msg)
        self.aliases: dict[int, int] = {}
        self.by_issue: dict[int, str] = {}
        for key, topic in self.topics.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key):
                msg = "INVALID_CATALOG_POLICY"
                raise Failure(msg)
            title = topic.get("title")
            if (
                not isinstance(topic.get("members"), list)
                or not isinstance(title, str)
                or not 1 <= len(title) <= TOPIC_TITLE_MAX
            ):
                msg = "INVALID_CATALOG_POLICY"
                raise Failure(msg)
            members = cast("list[int]", topic.get("members"))
            number = topic.get("issue")
            if (
                type(number) is not int
                or number <= 0
                or number in self.by_issue
                or number not in members
            ):
                msg = "INVALID_CATALOG_POLICY"
                raise Failure(msg)
            self.by_issue[number] = key
            for old in members:
                if type(old) is not int or old <= 0 or old in self.aliases:
                    msg = "INVALID_CATALOG_POLICY"
                    raise Failure(msg)
                self.aliases[old] = number

    def route(self, event: dict[str, object], previous: int = 0) -> dict[str, object]:
        """Route one event by bounded operational identities only."""
        if previous in self.aliases:
            key = self.by_issue[self.aliases[previous]]
        else:
            labels = cast("dict[str, object]", event.get("labels", {}))
            scope = " ".join(
                str(labels.get(k, ""))
                for k in (
                    "namespace",
                    "component",
                    "service_id",
                    "deployment",
                    "statefulset",
                    "daemonset",
                    "container",
                    "job",
                    "job_name",
                    "service_name",
                    "unit",
                )
            ).lower()
            alert = str(labels.get("alertname", "")).lower()
            if (
                any(x in scope for x in ("spi-triage", "spi-github", "n8n-extensions"))
                or "spi triage" in alert
            ):
                key = "spi"
            elif "observer" in alert or "observer-membership" in scope:
                key = "observer"
            elif "aggregatedapi" in alert or "metrics.k8s.io" in scope:
                key = "metricsapi"
            elif any(x in scope for x in ("img-proxy", "imageproxy")) or "imageproxy" in alert:
                key = "imgproxy"
            elif "harbor" in scope or "harbor" in alert:
                key = "harbor"
            elif "lms" in scope or "lmsunavailable" in alert:
                key = "lms"
            elif "uptime-kuma" in scope:
                key = "kuma"
            elif any(x in scope for x in ("netbird", "stun", "vpn", "trojan")) or "vpn" in alert:
                key = "network"
            elif "otel" in scope:
                key = "observability"
            elif any(x in scope for x in ("rustfs", "nfs-", "storage")):
                key = "storage"
            elif "yandex-calendar" in scope or "yandex" in alert:
                key = "calendar"
            elif "n8n" in scope or "n8n" in alert:
                key = "n8n"
            elif "memoryovercommit" in alert:
                key = "memory"
            elif any(
                x in alert
                for x in ("nodeunreachable", "nodenotready", "kubeletinstanceunreachable")
            ):
                key = "node"
            elif any(
                x in alert
                for x in ("pressure", "resourcecontention", "diskspace", "nodefilesystem")
            ):
                key = "capacity"
            elif "compaction" in alert or "tsdb" in alert or "prometheusunavailable" in alert:
                key = "prometheus"
            elif "notification" in alert or "alertmanager" in alert:
                key = "notifications"
            elif any(x in scope for x in ("otel", "node-exporter", "monitoring-etcd")) or any(
                x in alert for x in ("metricsstale", "retentionmetrics", "targetdown")
            ):
                key = "observability"
            elif any(x in alert for x in ("imagepull", "registry")):
                key = "registry"
            elif str(labels.get("severity", "")).lower() not in {"critical", "high"} and any(
                x in alert for x in ("service", "podnotready", "replicasmismatch", "watchdog")
            ):
                key = "probes"
            else:
                key = "review"
        return {
            "version": 1,
            "topic": key,
            "issue": cast("int", self.topics[key]["issue"]),
            "reason": "Fixed workstream routing only; common root cause is not established.",
        }

    def issue(self, github: GitHubApi, route: dict[str, object]) -> dict[str, object]:
        """Create or update the routed issue without ever loading comment history.

        The analysis prompt carries no comment history.
        """
        key = cast("str", route.get("topic"))
        if (
            route.get("version") != 1
            or key not in self.topics
            or route.get("issue") != self.topics[key]["issue"]
        ):
            msg = "INVALID_CATALOG_TARGET"
            raise Failure(msg)
        row = github.request("GET", "/issues/" + str(route["issue"]))
        marker = "<!-- socrat-spi-catalog:v1:" + key + " -->"
        if (
            row.get("number") != route["issue"]
            or row.get("state") != "open"
            or "pull_request" in row
            or not str(row.get("title", "")).startswith("[SPI]")
            or marker not in (str(row.get("body") or ""))
        ):
            msg = "CATALOG_TARGET_UNAVAILABLE"
            raise Failure(msg)
        return {
            "number": row["number"],
            "title": cast("str", self.topics[key]["title"]),
            "body": route["reason"],
            "updated_at": row.get("updated_at", ""),
            "recent_comments": [],
        }

    def banner(self, route: dict[str, object], original_number: int) -> str:
        """Render the fixed workstream banner line for the routed report."""
        return (
            "## Managed workstream\n\nFiled under **"
            + cast("str", self.topics[cast("str", route["topic"])]["title"])
            + "**. This groups investigation work, not proven root causes. "
            + "The report retains its independent findings and evidence. "
            + "Model/legacy suggested issue: "
            + str(original_number)
            + ".\n\n"
        )
