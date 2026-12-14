"""Mypy-only shim re-exporting the flat ``controller_service`` sibling.

The runtime scripts import ``controller_service`` as a top-level module because
they place the directory holding ``controller_service.py`` on ``sys.path``. The
strict gate resolves that real file through its dotted module name (the same
way it resolves every other owned source), so this stub package simply re-exports
it under the flat name the callers use. It is type-check-time only and mirrors
the source exactly; it is not imported at runtime.
"""

from typing import Final

from scripts.controller_service import (
    GRAFANA_HOST as GRAFANA_HOST,
    GRAFANA_SERVICE as GRAFANA_SERVICE,
    HTTP_PORT as HTTP_PORT,
    LITELLM_HOST as LITELLM_HOST,
    NoRedirect as NoRedirect,
    check_litellm_route as check_litellm_route,
    grafana_transport as grafana_transport,
    litellm_transport as litellm_transport,
)

__all__: Final = [
    "GRAFANA_HOST",
    "GRAFANA_SERVICE",
    "HTTP_PORT",
    "LITELLM_HOST",
    "NoRedirect",
    "check_litellm_route",
    "grafana_transport",
    "litellm_transport",
]
