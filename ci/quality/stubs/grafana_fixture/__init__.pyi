"""Mypy-only shim re-exporting the flat ``grafana_fixture`` helper.

The runtime smoke checks import ``grafana_fixture`` as a top-level module because
they place the directory holding ``grafana_fixture.py`` on ``sys.path``. The strict
gate resolves that real file through its dotted module name (the same way it
resolves every other owned source), so this stub package re-exports it under the
flat name the callers use. It is type-check-time only and mirrors the source; it
is not imported at runtime.
"""

from typing import Final

from scripts.grafana_fixture import (
    SSH as SSH,
    cleanup as cleanup,
    preflight as preflight,
)

__all__: Final = ["SSH", "cleanup", "preflight"]
