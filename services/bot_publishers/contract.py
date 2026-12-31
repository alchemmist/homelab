"""Bound the two local admission APIs and the bot v1 result wire."""

import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from typing import NamedTuple, Protocol, cast
from uuid import UUID

MAX_FIELDS = 64
MAX_FINGERPRINT = 256
MAX_SOURCE = 2048
MAX_GROUP = 200
MAX_KEY = 1024
MAX_COPIES = 1000
PERSISTENT = 2
LIMIT = 262144
ALERTS = "bot-alerts"
FAILURES = "bot-failures"
OWNER = 891074228
ERRORS = {
    400: {"invalid_request"},
    401: {"unauthorized"},
    403: {"forbidden"},
    404: {"not_found"},
    409: {"conflict"},
    410: {"expired", "result_expired"},
    413: {"result_too_large"},
    422: {"invalid_request"},
    503: {"exhausted", "uncertain"},
}


class Properties(Protocol):
    """AMQP properties used by the bot contract."""

    content_type: str
    delivery_mode: int
    message_id: str
    correlation_id: str
    reply_to: str | None
    headers: dict[str, object] | None


def mapping(value: object) -> dict[str, object]:
    """Validate an object before inspecting its fields."""
    if not isinstance(value, dict):
        raise TypeError
    return cast("dict[str,object]", value)


def text(value: object) -> str:
    """Refuse implicit coercions."""
    if not isinstance(value, str):
        raise TypeError
    return value


def require(condition: object) -> None:
    """Reject invalid data without reflecting input."""
    if not condition:
        raise ValueError


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Refuse ambiguous key normalization."""
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def encode(value: object) -> bytes:
    """Canonical bot JSON, also rejecting non-finite numbers and lone surrogates."""
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def decode(raw: bytes) -> dict[str, object]:
    """Accept only UTF-8 object documents."""
    obj = mapping(json.loads(raw.decode(), object_pairs_hook=unique))
    encode(obj)
    return obj


def digest(value: object) -> str:
    """SPI normalizes with ASCII escapes, unlike the AMQP body."""
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Intent(NamedTuple):
    """Durable submission identity, serialization partition and optional SPI source."""

    request: str
    incident: str
    alert: dict[str, object]
    source: str | None


def project(lane: str, raw: dict[str, object], source: str | None) -> Intent:
    """Constrain each producer to its native structured alerts; never trust a destination."""
    fields = {"status", "fingerprint", "generatorURL", "startsAt", "endsAt", "name", "summary"}
    require(set(raw) <= fields | {"labels", "annotations"})
    require(all(isinstance(raw[key], str) for key in fields & raw.keys()))
    require(raw.get("status") in ("firing", "resolved"))
    for key, limit in (("labels", 1024), ("annotations", 16000)):
        values = mapping(raw.get(key, {}))
        require(len(values) <= MAX_FIELDS)
        require(all(isinstance(v, str) and len(v) <= limit for v in values.values()))
    labels = mapping(raw["labels"])
    require(labels.get("alertname"))
    fingerprint = text(raw.get("fingerprint", ""))
    require(len(fingerprint) <= MAX_FINGERPRINT)
    start = datetime.fromisoformat(text(raw["startsAt"]))
    require(start.tzinfo)
    if source is not None:
        require(lane == ALERTS)
        utc = start.astimezone(UTC).isoformat().replace("+00:00", "Z")
        episode = digest([source[:256], fingerprint or digest(labels), utc])
        alert = {**raw, "spi_episode": episode}
        return Intent(digest([episode, alert]), episode, alert, source)
    require(raw["status"] == "firing")
    if lane == FAILURES:
        workflow = text(labels.get("workflow_id", ""))
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,80}", workflow))
        require(workflow != "iZn7biFh6321a1w8")
        require(
            labels
            == {
                "workflow_id": workflow,
                "alertname": "N8nWorkflowExecutionFailed",
                "component": "n8n",
                "namespace": "automation",
                "severity": "warning",
            }
        )
        require(re.fullmatch(f"n8n-{workflow}-(trigger-)?[0-9]{{1,24}}", fingerprint))
        return Intent(digest(fingerprint), "N8nWorkflowExecutionFailed", raw, None)
    require(lane == ALERTS)
    match = re.fullmatch(r"monori-(mutation|release)-([1-9][0-9]{0,18})", fingerprint)
    if not match:
        raise ValueError
    kind, run = match.groups()
    name = "MonoriMutationReady" if kind == "mutation" else "MonoriReleaseFailed"
    require(labels.get("alertname") == f"{name}-{run}" and labels.get("component") == kind)
    return Intent(digest(raw), fingerprint, raw, None)


def submissions(lane: str, path: str, data: dict[str, object]) -> list[Intent]:
    """Bound admission by route and deployment, not a lane field supplied by n8n."""
    if lane == ALERTS and path == "/group":
        require(set(data) == {"externalURL", "alerts"})
        source = text(data["externalURL"])
        require(0 < len(source) <= MAX_SOURCE)
        alerts = data["alerts"]
        if not isinstance(alerts, list) or not 1 <= len(alerts) <= MAX_GROUP:
            raise ValueError
        return [project(lane, mapping(alert), source) for alert in alerts]
    require(path == ("/failure" if lane == FAILURES else "/monori"))
    require(
        set(data) == {"chat_id", "alert"}
        and type(data["chat_id"]) is int
        and data["chat_id"] == OWNER
    )
    return [project(lane, mapping(data["alert"]), None)]


def result(raw: bytes, props: Properties) -> dict[str, object]:
    """Check both result correlations before touching the ledger."""
    require(
        len(raw) <= LIMIT
        and props.delivery_mode == PERSISTENT
        and props.content_type == "application/json"
    )
    require(props.reply_to is None and not (set(props.headers or {}) - {"x-delivery-count"}))
    obj = decode(raw)
    require(type(obj["ok"]) is bool and type(obj["v"]) is int and obj["v"] == 1)
    require(obj["op"] == "postMessage" and type(obj["status"]) is int)
    require(
        isinstance(obj["id"], str)
        and str(UUID(obj["id"])) == obj["id"] == props.message_id == props.correlation_id
    )
    kind = "data" if obj["ok"] else "error"
    require(set(obj) == {"v", "id", "op", "ok", "status", kind} and isinstance(obj[kind], dict))
    status = cast("int", obj["status"])
    if obj["ok"]:
        require(obj["status"] in (200, 202))
    else:
        require(
            set(mapping(obj["error"])) == {"code"}
            and text(mapping(obj["error"])["code"]) in ERRORS.get(status, set())
        )
    return obj


def validate_receipt(data: dict[str, object], episode: str | None) -> None:
    """Require an actual card and actual copy pairs, including the immutable SPI binding."""
    require(
        set(data)
        <= {"key", "id", "chat_id", "copies", "episode", "immutable_key", "attachments", "replayed"}
    )
    require("replayed" not in data or type(data["replayed"]) is bool)
    key = text(data["key"])
    require(0 < len(key) <= MAX_KEY)
    if episode:
        require(data.get("immutable_key") is True and data.get("episode") == episode)
        require(key.endswith("/spi/" + episode))
    else:
        require("episode" not in data and "immutable_key" not in data)
    copies = data["copies"]
    if not isinstance(copies, list) or len(copies) > MAX_COPIES:
        raise ValueError
    for copy in copies:
        require(isinstance(copy, dict) and set(copy) <= {"chat_id", "message_id", "replayed"})
        require(
            type(copy["chat_id"]) is int
            and ("replayed" not in copy or type(copy["replayed"]) is bool)
        )
        require(type(copy["message_id"]) is int and copy["message_id"] > 0)
    if "chat_id" in data or "id" in data:
        require(type(data["chat_id"]) is int and type(data["id"]) is int)
        require(
            any(
                row["chat_id"] == data["chat_id"] and row["message_id"] == data["id"]
                for row in copies
            )
        )
    _attachments(data.get("attachments", []))


def _attachments(value: object) -> None:
    """Validate media status metadata without accepting arbitrary attachments."""
    if not isinstance(value, list):
        raise TypeError
    for entry in value:
        obj = mapping(entry)
        require(set(obj) <= {"chat_id", "slot", "status", "message_id"})
        require(
            type(obj["chat_id"]) is int and type(obj["slot"]) is int and obj["slot"] in (0, 1, 2)
        )
        require(obj["status"] in ("pending", "sent", "superseded"))
        require(obj.get("message_id") is None or type(obj["message_id"]) is int)
