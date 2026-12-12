"""Generation-only bounds; historical REPORT_SCHEMA and stored evidence stay intact.

``ASCII`` is the printable set excluding double quote and backslash, so no
mandatory JSON escaping is needed. A compact ASCII report fits the original
2500-token allowance even without BPE merges; JSON whitespace/Unicode escaping
or an upstream ignoring the schema can still exhaust a completion, so partial
JSON output is never salvaged.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Collection

    from services.spi.backend.core import REPORT_SCHEMA, Failure, validate
else:
    from core import REPORT_SCHEMA, Failure, validate

ASCII = r"[\x20-\x21\x23-\x5b\x5d-\x7e]"
TEXT_LIMITS = {
    "title": 96,
    "summary": 160,
    "match_reason": 96,
    "impact": 128,
    "alert_assessment": 128,
}
ARRAY_LIMITS = {
    "facts": (3, 120),
    "hypotheses": (2, 96),
    "service_actions": (2, 96),
    "monitoring_actions": (2, 96),
    "missing_evidence": (2, 96),
}


def guided_report_schema(
    ids: Collection[str] | None = None,
    issue_numbers: Collection[int] = (0,),
) -> dict[str, object]:
    """Clone REPORT_SCHEMA with generation-only prose and array bounds.

    Multiple bounded pattern fields hit a compiler assertion in xgrammar
    0.2.7, so native maxLength bounds the prose and only facts carry a
    citation regex. With a nonempty ``ids`` allowlist, xgrammar 0.2.7 ignores
    maxLength when a pattern is present, so the actual length bound —
    citation included — lives inside the regex itself; the id restriction is
    applied again after decoding against the exact allowlist and never
    replaces citation or safety validation. An empty allowlist disables
    fact items entirely.
    """
    result = copy.deepcopy(REPORT_SCHEMA)
    props = cast("dict[str, object]", result["properties"])
    for key, limit in TEXT_LIMITS.items():
        cast("dict[str, object]", props[key]).update(minLength=1, maxLength=limit)
    facts = cast("dict[str, object]", props["facts"])
    facts["maxItems"] = ARRAY_LIMITS["facts"][0]
    facts_items = cast("dict[str, object]", facts["items"])
    facts_items.update(minLength=1, maxLength=ARRAY_LIMITS["facts"][1])
    facts_items["pattern"] = "^" + ASCII + "{1,120}$"
    for key, (count, length) in ARRAY_LIMITS.items():
        field = cast("dict[str, object]", props[key])
        field.update(maxItems=count)
        cast("dict[str, object]", field["items"]).update(minLength=1, maxLength=length)
    cast("dict[str, object]", props["issue_number"]).update(
        maximum=2147483647, enum=sorted({0, *issue_numbers})
    )
    if ids is not None:
        if ids:
            prefix = ARRAY_LIMITS["facts"][1] - max(len(x) + 2 for x in ids) - 1
            facts_items["pattern"] = (
                "^"
                + ASCII
                + "{0,"
                + str(prefix)
                + "}"
                + r"\[(?:"
                + "|".join(re.escape(x) for x in ids)
                + r")\]\.$"
            )
        else:
            facts["maxItems"] = 0
    return result


class IncompleteSentence(Failure):
    """A generated report field ended before its sentence was complete."""


def validate_generated_report(
    value: object,
    schema: dict[str, object],
    reference_ids: Collection[str] | None = None,
) -> dict[str, object]:
    """Reject field-cap fragments, never silently publish them as full findings.

    A complete sentence may precede one or more trailing [Exxx] citations;
    only known artifact IDs — and only for validation purposes — are
    interpreted, so the output is never rewritten, never gets appended
    punctuation and is never salvaged or shortened.
    """
    validate(value, schema)
    document = cast("dict[str, object]", value)
    allowed = set(reference_ids) if reference_ids is not None else set()
    for key in (set(TEXT_LIMITS) - {"title"}) | set(ARRAY_LIMITS):
        field = document[key]
        texts: list[object] = field if isinstance(field, list) else [field]
        for text in texts:
            raw = cast("str", text)
            prose = raw.rstrip()
            trailing = re.search(r"(?:\s*\[E[0-9]{3}\])+$", prose)
            if trailing:
                refs = set(re.findall(r"E[0-9]{3}", trailing.group()))
                if refs and refs <= allowed:
                    prose = prose[: trailing.start()].rstrip()
            if not prose.endswith((".", "?", "!")) or prose.endswith("..."):
                logging.getLogger(__name__).warning(
                    "generated_report_rejected %s",
                    json.dumps(
                        {"field": key, "reason": "INCOMPLETE_SENTENCE", "chars": len(raw)},
                        sort_keys=True,
                    ),
                )
                msg = "INVALID_MODEL_SCHEMA"
                raise IncompleteSentence(msg)
    return document
