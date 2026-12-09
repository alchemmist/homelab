"""Render bounded, deterministic Loki retention; no cluster operations.

Service keys are exact service_name values, not arbitrary LogQL selectors.
ANY extension beyond legacy 14d requires measured capacity approval.
"""

import argparse
import json
import re
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "deploy/monitoring/otel/retention-policy.json"
COPIES = [ROOT / p for p in ("deploy/monitoring/otel/loki.yaml", "charts/loki/files/loki.yaml")]
LEVELS = {"trace", "debug", "info", "warn", "error", "fatal", "unknown"}
HOURS_MIN = 24
HOURS_MAX = 8760
LEGACY_UNKNOWN_HOURS = 336
SAMPLE_SECONDS_MIN = 604800
GROWTH_DAYS_COEFF = 2
CAPACITY_NUMERATOR = 4
CAPACITY_DENOMINATOR = 5


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded policy mapping."""
    return cast("dict[str, object]", value)


def rules(policy: "dict[str, object]") -> tuple[int, "list[tuple[int, str, int]]"]:
    """Validate the retention policy and emit its bounded stream rules.

    Without representative per-level measurements there is no severity
    discount: all observed growth is charged at the longest requested
    retention.
    """
    if policy.get("schemaVersion") != 1:
        message = "Unsupported policy schema"
        raise ValueError(message)
    fallback = cast("int", policy["fallbackHours"])
    severity_hours = cast("dict[str, int]", policy["severityHours"])

    def hours(value: object, level: str) -> int:
        require(
            type(value) is int,
            "Retention must be integer hours between 24h and 365d",
        )
        limit = cast("int", value)
        require(
            HOURS_MIN <= limit <= HOURS_MAX,
            "Retention must be integer hours between 24h and 365d",
        )
        require(
            level != "unknown" or value == LEGACY_UNKNOWN_HOURS,
            "Unknown and fallback must preserve legacy 14d",
        )
        if limit > LEGACY_UNKNOWN_HOURS:
            raw_approval = _g(policy.get("capacityApproval") or {})
            require(
                all(
                    isinstance(raw_approval.get(k), str) and str(raw_approval[k]).strip()
                    for k in ("measuredAt", "evidence", "approvedBy")
                ),
                "Any extension beyond 14d requires measured capacity approval",
            )
            charged = cast("dict[str, int]", raw_approval)
            fields = (
                "budgetBytes",
                "projectedBytes",
                "measuredAllocatedBytes",
                "filesystemCapacityBytes",
                "filesystemAvailableBytes",
                "otherWorkloadsReserveBytes",
                "transientReserveBytes",
                "dailyGrowthUpperBytes",
                "sampleSeconds",
            )
            require(
                not any(type(charged.get(k)) is not int or charged[k] <= 0 for k in fields),
                "Capacity measurements and reserves must be positive integers",
            )
            longest = max(
                [
                    fallback,
                    *severity_hours.values(),
                    *(
                        h
                        for overrides in _g(policy.get("services", {})).values()
                        for h in cast("dict[str, int]", overrides).values()
                    ),
                ]
            )
            minimum = (
                charged["measuredAllocatedBytes"]
                + GROWTH_DAYS_COEFF
                * charged["dailyGrowthUpperBytes"]
                * ((longest + 23) // HOURS_MIN)
                + charged["transientReserveBytes"]
            )
            headroom = (
                charged["filesystemAvailableBytes"]
                + charged["measuredAllocatedBytes"]
                - (charged["filesystemCapacityBytes"] + CAPACITY_NUMERATOR) // CAPACITY_DENOMINATOR
                - charged["otherWorkloadsReserveBytes"]
            )
            require(
                charged["sampleSeconds"] >= SAMPLE_SECONDS_MIN
                and charged["filesystemAvailableBytes"] <= charged["filesystemCapacityBytes"]
                and minimum <= charged["projectedBytes"] <= charged["budgetBytes"] <= headroom,
                "Need representative 7d evidence, conservative projection "
                "and 20% filesystem reserve",
            )
        return limit

    require(
        set(severity_hours) == LEVELS,
        "All seven normalized severity policies are required",
    )
    candidates: list[object] = [
        fallback,
        *severity_hours.values(),
        *(
            h
            for overrides in _g(policy.get("services", {})).values()
            for h in cast("dict[str, int]", overrides).values()
        ),
    ]
    require(
        not any(type(h) is not int or not HOURS_MIN <= h <= HOURS_MAX for h in candidates),
        "Retention must be integer hours between 24h and 365d",
    )
    hours(fallback, "unknown")
    result: list[tuple[int, str, int]] = []
    for level, value in sorted(severity_hours.items()):
        result.append((10, "{severity=" + json.dumps(level) + "}", hours(value, level)))
    for service, overrides in sorted(_g(policy.get("services", {})).items()):
        require(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,199}", service),
            "Unsafe or empty service name",
        )
        require(
            overrides and set(cast("dict[str, int]", overrides)) <= LEVELS,
            "Service overrides must map normalized severity to hours",
        )
        for level, value in sorted(cast("dict[str, int]", overrides).items()):
            selector = (
                "{service_name=" + json.dumps(service) + ",severity=" + json.dumps(level) + "}"
            )
            result.append((100, selector, hours(value, level)))
    return fallback, result


def render(text: str, policy: "dict[str, object]") -> str:
    """Stamp the validated retention rules into one Loki configuration text.

    Only the limits retention stanza is replaced, preserving all
    unrelated Loki settings; stream selectors keep the reviewed
    yaml-lint double-quote style so rendering stays idempotent, and
    the schema migration date stays quoted exactly as reviewed.
    """
    fallback, streams = rules(policy)
    block = "  retention_period: " + str(fallback) + "h\n  retention_stream:\n"
    for priority, selector, period in streams:
        block += (
            "    - selector: "
            + json.dumps(selector)
            + f"\n      priority: {priority}\n      period: {period}h\n"
        )
    text, count = re.subn(
        r"  retention_period:.*?\n(?=  allow_structured_metadata:)",
        block,
        text,
        flags=re.DOTALL,
    )
    if count != 1:
        message = "Expected one bounded limits retention stanza"
        raise ValueError(message)
    return text.replace("- from: '2026-01-01'", '- from: "2026-01-01"')


def main() -> None:
    """Render or verify Loki retention copies from the checked-in policy."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--policy", type=Path, default=POLICY)
    args = parser.parse_args()
    policy = cast("dict[str, object]", json.loads(args.policy.read_text()))
    rendered = render(COPIES[0].read_text(), policy)
    for path in COPIES:
        if args.check:
            if path.read_text() != rendered:
                message = f"Retention/config drift: {path.relative_to(ROOT)}"
                raise SystemExit(message)
        else:
            path.write_text(rendered)


if __name__ == "__main__":
    main()
