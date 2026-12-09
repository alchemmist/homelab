#!/usr/bin/env python3
"""OFFLINE prototype: deterministic shared DNS decision, never apply/publish.

Needs independent non-local backend-aware observations for every required vantage.
Partitioned, stale or missing observations HOLD the previous publication and demand
operator review. No claim that DNS solves client-specific filtering. Deployment,
trusted collector transport, leadership and consumer leases remain separate gates.
"""

import argparse
import copy
import hashlib
import json
from pathlib import Path
from typing import cast

ENTRIES = ("home", "vps")
MIN_STREAK_THRESHOLD = 2
MIN_DISTINCT_VANTAGES = 2
MAX_VANTAGE_ID_LENGTH = 64
MAX_OBSERVATIONS_PER_ROUND = 32
MAX_INPUT_BYTES = 65_536


def initial(published: list[str]) -> dict[str, object]:
    """Build the initial publication state for a known nonempty entry set."""
    if not published or not set(published) <= set(ENTRIES):
        msg = "Nonempty known publication required"
        raise ValueError(msg)
    return {
        "published": sorted(set(published)),
        "last_round": -1,
        "last_fingerprint": None,
        "streaks": {entry: {"up": 0, "down": 0} for entry in ENTRIES},
        "watermarks": {},
    }


def require_valid_policy(now: int, max_age: int, threshold: int) -> None:
    """Fail on malformed clocks or out-of-range freshness/streak policy."""
    if type(now) is not int or threshold < MIN_STREAK_THRESHOLD or max_age < 1:
        msg = "Invalid policy"
        raise ValueError(msg)


def require_valid_inputs(state: dict[str, object], required: dict[str, list[str]]) -> None:
    """Fail unless the publication state and required vantage registry are sane."""
    if set(required) != set(ENTRIES):
        msg = "Complete entry policy required"
        raise ValueError(msg)
    if not state.get("published") or not set(cast("list[str]", state["published"])) <= set(ENTRIES):
        msg = "Invalid previous publication"
        raise ValueError(msg)
    for entry in ENTRIES:
        values: object = required[entry]
        if not isinstance(values, list) or not all(
            isinstance(v, str) and 0 < len(v) <= MAX_VANTAGE_ID_LENGTH for v in values
        ):
            msg = "Invalid vantage registry"
            raise ValueError(msg)
        if len(set(required[entry])) < MIN_DISTINCT_VANTAGES:
            msg = (
                "Two distinct configured vantage IDs required; "
                "independence must be attested separately"
            )
            raise ValueError(msg)


def collect_rows(
    observations: list[dict[str, object]],
) -> dict[tuple[str, str], dict[str, object]]:
    """Index bounded round observations by (entry, vantage), validating shape."""
    rows: dict[tuple[str, str], dict[str, object]] = {}
    for o in observations:
        if o.get("entry") not in ENTRIES or not isinstance(o.get("vantage"), str):
            msg = "Unknown observation"
            raise ValueError(msg)
        key = (cast("str", o["entry"]), cast("str", o["vantage"]))
        if key in rows:
            msg = "Duplicate vantage for entry"
            raise ValueError(msg)
        if (
            type(o.get("checked_at")) is not int
            or type(o.get("backend_ok")) is not bool
            or type(o.get("local_only")) is not bool
        ):
            msg = "Malformed evidence"
            raise ValueError(msg)
        rows[key] = o
    return rows


def fresh_evidence(candidates: list[dict[str, object] | None], now: int, max_age: int) -> bool:
    """Return True if all required vantages are fresh, backend and non-local."""
    return all(
        o is not None and not o["local_only"] and 0 <= now - cast("int", o["checked_at"]) <= max_age
        for o in candidates
    )


def has_reused_evidence(
    entry: str, candidates: list[dict[str, object]], state: dict[str, object]
) -> bool:
    """Return True if any vantage presented a timestamp at or before its watermark."""
    watermarks = cast("dict[str, int]", state["watermarks"])
    return any(
        cast("int", o["checked_at"]) <= watermarks.get(entry + "|" + cast("str", o["vantage"]), -1)
        for o in candidates
    )


def reset_streak(nxt: dict[str, object], entry: str) -> None:
    """Clear an entry's up/down streak counters after a holding outcome."""
    cast("dict[str, dict[str, int]]", nxt["streaks"])[entry] = {"up": 0, "down": 0}


def entry_status(
    entry: str,
    candidates: list[dict[str, object] | None],
    state: dict[str, object],
    nxt: dict[str, object],
    now: int,
    max_age: int,
) -> str:
    """Return the outcome for one entry, updating watermarks and streaks.

    Every required vantage must contribute a NEW timestamp,
    not reused samples.
    """
    if not fresh_evidence(candidates, now, max_age):
        reset_streak(nxt, entry)
        return "missing_stale_or_local"
    if has_reused_evidence(entry, cast("list[dict[str, object]]", candidates), state):
        reset_streak(nxt, entry)
        return "reused_evidence"
    watermarks = cast("dict[str, int]", nxt["watermarks"])
    for o in candidates:
        if o is None:
            msg = "Fresh evidence cannot expose a missing required vantage"
            raise ValueError(msg)
        watermarks[entry + "|" + cast("str", o["vantage"])] = cast("int", o["checked_at"])
    passed = [cast("bool", o["backend_ok"]) for o in cast("list[dict[str, object]]", candidates)]
    streaks = cast("dict[str, dict[str, int]]", nxt["streaks"])
    if any(passed) and not all(passed):
        reset_streak(nxt, entry)
        return "partitioned"
    kind = "up" if all(passed) else "down"
    streaks[entry][kind] += 1
    streaks[entry]["down" if kind == "up" else "up"] = 0
    return kind


def propose_publication(
    state: dict[str, object], nxt: dict[str, object], threshold: int
) -> set[str]:
    """Add/drop entries once their up/down streaks cross the threshold."""
    proposed = set(cast("list[str]", state["published"]))
    streaks = cast("dict[str, dict[str, int]]", nxt["streaks"])
    for entry in ENTRIES:
        if streaks[entry]["up"] >= threshold:
            proposed.add(entry)
        if streaks[entry]["down"] >= threshold:
            proposed.discard(entry)
    return proposed


def decision_of(*, hold: bool, nxt: dict[str, object], state: dict[str, object]) -> str:
    """Translate the hold flag and proposed publication into a decision."""
    if hold:
        return "hold_review"
    if nxt["published"] != state["published"]:
        return "candidate_change"
    return "hold_hysteresis_or_stable"


def plan(
    state: dict[str, object],
    batch: dict[str, object],
    required: dict[str, list[str]],
    now: int,
    max_age: int = 90,
    threshold: int = 3,
) -> dict[str, object]:
    """Plan one bounded offline decision round from reviewed observations.

    The exact same accepted result must be distributed to
    ALL authorities; neither local loopback nor independent
    per-authority rendering is consensus.
    """
    require_valid_policy(now, max_age, threshold)
    require_valid_inputs(state, required)
    if (
        type(batch.get("round")) is not int
        or len(cast("list[object]", batch.get("observations", []))) > MAX_OBSERVATIONS_PER_ROUND
    ):
        msg = "Invalid bounded round"
        raise ValueError(msg)
    fingerprint = hashlib.sha256(
        json.dumps(batch, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if cast("int", batch["round"]) < cast("int", state["last_round"]):
        msg = "Out-of-order round"
        raise ValueError(msg)
    if batch["round"] == state["last_round"]:
        if fingerprint != state["last_fingerprint"]:
            msg = "Same round changed payload"
            raise ValueError(msg)
        return {
            "state": copy.deepcopy(state),
            "writes": False,
            "duplicate": True,
            "decision": "hold_duplicate",
            "ready_to_publish": False,
        }
    nxt = copy.deepcopy(state)
    nxt["last_round"] = batch["round"]
    nxt["last_fingerprint"] = fingerprint
    rows = collect_rows(cast("list[dict[str, object]]", batch["observations"]))
    status: dict[str, object] = {}
    hold = False
    for entry in ENTRIES:
        candidates = [rows.get((entry, v)) for v in required[entry]]
        status[entry] = entry_status(entry, candidates, state, nxt, now, max_age)
        hold = hold or status[entry] not in ("up", "down")
    proposed = set(cast("list[str]", state["published"]))
    if not hold:
        proposed = propose_publication(state, nxt, threshold)
        if not proposed:
            hold = True
            status["publication"] = "would_be_empty"
    if not hold:
        nxt["published"] = sorted(proposed)
    return {
        "state": nxt,
        "writes": False,
        "decision": decision_of(hold=hold, nxt=nxt, state=state),
        "observations": status,
        "ready_to_publish": False,
        "gate": "OFFLINE ONLY; publisher/leadership/leases and partition policy not approved",
    }


def main() -> None:
    """Execute main."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path)
    args = p.parse_args()
    if args.input.stat().st_size > MAX_INPUT_BYTES:
        msg = "Input batch exceeds the offline bound"
        raise ValueError(msg)
    data = json.loads(args.input.read_text())
    print(
        json.dumps(
            plan(data["state"], data["batch"], data["required"], data["now"]),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
