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
ANCHOR_COMMENT_CEILING = 2500
TOPIC_TITLE_MAX = 160


ROUTING_RULES = (
    ("spi", ("spi-triage", "spi-github", "n8n-extensions"), ("spi triage",)),
    ("observer", ("observer-membership",), ("observer",)),
    ("metricsapi", ("metrics.k8s.io",), ("aggregatedapi",)),
    ("imgproxy", ("img-proxy", "imageproxy"), ("imageproxy",)),
    ("harbor", ("harbor",), ("harbor",)),
    ("lms", ("lms",), ("lmsunavailable",)),
    ("kuma", ("uptime-kuma",), ()),
    ("network", ("netbird", "stun", "vpn", "trojan"), ("vpn",)),
    ("observability", ("otel",), ()),
    ("storage", ("rustfs", "nfs-", "storage"), ()),
    ("calendar", ("yandex-calendar",), ("yandex",)),
    ("n8n", ("n8n",), ("n8n",)),
    ("memory", (), ("memoryovercommit",)),
    ("node", (), ("nodeunreachable", "nodenotready", "kubeletinstanceunreachable")),
    ("capacity", (), ("pressure", "resourcecontention", "diskspace", "nodefilesystem")),
    ("prometheus", (), ("compaction", "tsdb", "prometheusunavailable")),
    ("notifications", (), ("notification", "alertmanager")),
    (
        "observability",
        ("otel", "node-exporter", "monitoring-etcd"),
        ("metricsstale", "retentionmetrics", "targetdown"),
    ),
    ("registry", (), ("imagepull", "registry")),
)


def _topic(scope: str, alert: str, severity: object) -> str:
    """Use the first matching workstream, then the severity-dependent probe fallback."""
    for key, sources, alerts in ROUTING_RULES:
        if any(source in scope for source in sources) or any(term in alert for term in alerts):
            return key
    if str(severity).lower() not in {"critical", "high"} and any(
        term in alert for term in ("service", "podnotready", "replicasmismatch", "watchdog")
    ):
        return "probes"
    return "review"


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


def valid_topic_marker(body: object, topic: str) -> bool:
    """Require a single standalone catalog declaration in the raw issue body."""
    marker = f"<!-- socrat-spi-catalog:v1:{topic} -->"
    return (
        isinstance(body, str)
        and body.count("socrat-spi-catalog:") == 1
        and marker in body.replace("\r\n", "\n").split("\n")
    )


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
            key = _topic(scope, alert, labels.get("severity", ""))
        return {
            "version": 1,
            "topic": key,
            "issue": cast("int", self.topics[key]["issue"]),
            "reason": "Fixed workstream routing only; common root cause is not established.",
        }

    def resume(self, record: dict[str, object], event: dict[str, object]) -> dict[str, object]:
        """Refresh unsent destinations without changing the model report or match evidence."""
        resolved = record.get("resolved_issue")
        if record.get("catalog_route"):
            route = self.current_route(cast("dict[str, object]", record["catalog_route"]))
        else:
            report = cast("dict[str, object]", record.get("report") or {})
            route = self.route(
                event, previous=cast("int", resolved or report.get("issue_number", 0))
            )
        if resolved:
            if type(resolved) is not int or self.aliases.get(resolved) != route["issue"]:
                msg = "INVALID_CATALOG_TARGET"
                raise Failure(msg)
            record["resolved_issue"] = route["issue"]
        record["catalog_route"] = route
        return route

    def current_route(self, route: dict[str, object]) -> dict[str, object]:
        """Refresh an unsent route only through an explicit same-topic membership."""
        old = route.get("issue")
        if (
            type(route.get("version")) is not int
            or route.get("version") != 1
            or type(old) is not int
            or old not in self.aliases
            or self.by_issue[self.aliases[old]] != route.get("topic")
        ):
            msg = "INVALID_CATALOG_TARGET"
            raise Failure(msg)
        return {**route, "issue": self.aliases[old]}

    def issue(self, github: GitHubApi, route: dict[str, object]) -> dict[str, object]:
        """Validate the live anchor using issue metadata only."""
        key = cast("str", route.get("topic"))
        if (
            route.get("version") != 1
            or key not in self.topics
            or route.get("issue") != self.topics[key]["issue"]
        ):
            msg = "INVALID_CATALOG_TARGET"
            raise Failure(msg)
        row = github.request("GET", "/issues/" + str(route["issue"]))
        if (
            row.get("number") != route["issue"]
            or row.get("state") != "open"
            or "pull_request" in row
            or not str(row.get("title", "")).startswith("[SPI]")
            or not valid_topic_marker(row.get("body"), key)
        ):
            msg = "CATALOG_TARGET_UNAVAILABLE"
            raise Failure(msg)
        if row.get("locked"):
            msg = "CATALOG_TARGET_LOCKED"
            raise Failure(msg)
        comments = row.get("comments")
        if type(comments) is not int or comments < 0:
            msg = "CATALOG_TARGET_UNAVAILABLE"
            raise Failure(msg)
        if comments >= ANCHOR_COMMENT_CEILING:
            msg = "CATALOG_TARGET_FULL"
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
