"""Opt-in pinned Open WebUI source-safe HTTP-only instrumentation profile.

Replaces the native Instrumentor factory BEFORE native setup imports it, not
installed application files. Uses official HTTP instrumentors without native
Redis-command/SQL-statement/full-URL/error-message hooks. Not blanket unsupported
coverage: DB/Redis tracing is intentionally disabled pending source-safe hooks.
SDK source privacy guard must already be active before this module installs.
"""

import sys
from typing import override


def activate() -> None:
    """Install the source-safe HTTP-only profile before native setup."""
    from opentelemetry.sdk.trace import TracerProvider

    if not getattr(TracerProvider, "_homelab_source_privacy", False):
        msg = "Early before-export source guard must be active first"
        raise ValueError(msg)
    if "open_webui.utils.telemetry.setup" in sys.modules:
        msg = "Native setup already imported; never allow late unsafe-hook fallback"
        raise ValueError(msg)
    from open_webui.utils.telemetry import instrumentors as native

    if getattr(native.Instrumentor, "_homelab_http_only_profile", False):
        return

    class SourceSafeHttpInstrumentor(native.Instrumentor):
        """Install only the reviewed official HTTP instrumentors."""

        _homelab_http_only_profile = True

        @override
        def _instrument(self, **kwargs: object) -> None:
            """Attach the pinned HTTP-only instrumentor stack to the app."""
            self.instrumentors = []
            native.FastAPIInstrumentor.instrument_app(
                app=self.app,
                http_capture_headers_server_request=[],
                http_capture_headers_server_response=[],
            )
            for cls in [
                native.RequestsInstrumentor,
                native.HTTPXClientInstrumentor,
                native.AioHttpClientInstrumentor,
            ]:
                instrumentor = cls()
                instrumentor.instrument()
                self.instrumentors.append(instrumentor)

        @override
        def _uninstrument(self, **kwargs: object) -> None:
            """Detach the HTTP-only instrumentors without touching the app."""
            native.FastAPIInstrumentor.uninstrument_app(self.app)
            for instrumentor in getattr(self, "instrumentors", []):
                instrumentor.uninstrument()

    vars(native)["Instrumentor"] = SourceSafeHttpInstrumentor
