"""Typed surface of the analysis-only top-level import of `graph_evidence.py`."""

import os as os
from collections.abc import Mapping, Sequence
from pathlib import Path

from graph_client import GraphClient

ARTIFACT_ROOT: Path

def read_artifact(ref: object) -> bytes: ...
def collect(
    event: Mapping[str, object],
    client: GraphClient,
    *,
    deadline: float | None = ...,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]: ...
def attach(
    bundle: dict[str, object],
    artifacts: list[dict[str, object]],
    missing: Sequence[dict[str, object]] = ...,
) -> dict[str, object]: ...
