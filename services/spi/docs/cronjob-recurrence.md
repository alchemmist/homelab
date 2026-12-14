# Review recurring CronJob problems without merging incidents

The [offline helper](../scripts/cronjob_recurrence.py) runs after the
[episode experiment](episode-replay.md). A delivery marker identifies an event;
an episode has its own recovery; distinct Jobs can suggest one problem for
human investigation. A problem candidate never authorizes an action, changes
an episode decision or closes a Job. No runtime, queue or GitHub integration.

## Evidence boundary

From the repository root, call `candidates(events, evidence)` with a complete
bounded list of trusted `Observation` objects in receipt order and a map from
firing markers to `RunEvidence`. Use private inputs only. The caller must
verify the Job controller reference against a CronJob object from the same
cluster and namespace, using both name and UID, and verify the failed attempt
and its immutable image digest before projecting facts. Do not infer identity
from generated names, labels, schedule frequency or an LLM narrative. This
helper checks projected fields for consistency; it cannot authenticate them.
Missing ancestry or digest means no evidence entry, not a placeholder value.
Use a stable diagnostic signature from reviewed evidence, not raw logs.

- Validate exact duplicate/conflict handling with the existing simulator.
  Fail on ambiguous markers. An exact redelivery is not a new run.
- Require one unambiguous low/medium diagnostic context per distinct Job UID.
  If any firing within the run lacks proof, escalates or differs, exclude that
  entire run from suggestions. Keep all original decisions for separate review.
- Match cluster, namespace, CronJob UID, alert family, failure mode, severity,
  image, signature, evidence and impact exactly. No cross-family joins or
  approximation. Run-specific digests may prevent links; never relax matching
  merely to improve counts.
- Group at least two distinct runs whose first observations are less than
  24 hours from the earliest in that group. This is a fixed offline review
  horizon, not an inference throttle. Recompute from the full snapshot after
  late evidence. First/last refer to firing observations, not impact duration.
- Each run retains firing markers paired only with matching episode and scope
  recoveries. A missing match is unknown, not confirmation of ongoing impact.
  Review the original event stream for unmatched or out-of-order resolutions.

## Synthetic check

`uv run --locked pytest -q tests/medium/test_spi_cronjob_recurrence.py`
includes 220 different Job UIDs on a synthetic five-minute schedule with
identical verified facts. With proof: one problem candidate, 220 independent
analysis decisions and 220 distinct recoveries. Without proof: zero candidates.
No external calls. The count resembles the redelivery reports in #17 but the
schedule, identities and outcomes are synthetic. Do not apply this ratio to
history, costs or actual incident counts. Production adoption still requires
independent review of false associations and misses under #960.
