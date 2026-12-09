"""Tests for the OpenTelemetry Open WebUI source profile."""

import importlib.util
import operator
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
PRIVACY_FLAG = "_homelab_source_privacy"
INSTRUMENT_HOOK = "_instrument"
UNINSTRUMENT_HOOK = "_uninstrument"
TRACER_PROVIDER_ATTR = "TracerProvider"
INSTRUMENTORS_ATTR = "instrumentors"


def module() -> ModuleType:
    """Test behavior for module."""
    spec = importlib.util.spec_from_file_location(
        "webui_profile", ROOT / "scripts/otel-open-webui-source-profile.py"
    )
    if spec is None or spec.loader is None:
        failure = "webui profile helper missing for test"
        raise SystemExit(failure)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def fixtures() -> tuple[
    list[str | dict[str, object]],
    SimpleNamespace,
    type,
    dict[str, ModuleType],
]:
    """Build the fake native instrumentor surface and guarded provider flag."""
    calls: list[str | dict[str, object]] = []

    class Native:
        def __init__(self, app: object, db_engine: object) -> None:
            """Keep the reviewed native instrumentor constructor shape."""
            self.app = app
            self.db_engine = db_engine

    class Http:
        def instrument(self) -> None:
            calls.append("http")

        def uninstrument(self) -> None:
            calls.append("http-stop")

    class FastApi:
        @staticmethod
        def instrument_app(**kwargs: object) -> None:
            """Record the reviewed FastAPI instrument keyword call."""
            calls.append(kwargs)

        @staticmethod
        def uninstrument_app(app: object) -> None:
            """Record the reviewed FastAPI uninstrument call.

            The fake keeps the reviewed uninstrument_app
            signature.
            """
            del app
            calls.append("fastapi-stop")

    native = SimpleNamespace(
        Instrumentor=Native,
        FastAPIInstrumentor=FastApi,
        RequestsInstrumentor=Http,
        HTTPXClientInstrumentor=Http,
        AioHttpClientInstrumentor=Http,
    )
    sdk = ModuleType("opentelemetry.sdk.trace")
    setattr(sdk, TRACER_PROVIDER_ATTR, type("GuardedProvider", (), {PRIVACY_FLAG: True}))
    telemetry = ModuleType("open_webui.utils.telemetry")
    setattr(telemetry, INSTRUMENTORS_ATTR, native)
    modules = {
        "opentelemetry": ModuleType("opentelemetry"),
        "opentelemetry.sdk": ModuleType("opentelemetry.sdk"),
        "opentelemetry.sdk.trace": sdk,
        "open_webui": ModuleType("open_webui"),
        "open_webui.utils": ModuleType("open_webui.utils"),
        "open_webui.utils.telemetry": telemetry,
    }
    provider = cast("type", getattr(sdk, TRACER_PROVIDER_ATTR))
    return calls, native, provider, modules


class OpenWebuiProfileTests(unittest.TestCase):
    """Check the Open WebUI instrumentation source profile coverage."""

    def test_only_http_instrumentors_no_body_serializing_or_duplicate_signals(
        self,
    ) -> None:
        """Only http instrumentors no body serializing or duplicate signals.

        The profile is audited against the native private
        protocol by name.
        """
        calls, native, _provider, modules = fixtures()
        with patch.dict(sys.modules, modules):
            module().activate()
            profile = native.Instrumentor("app", "never-connected-db")
            operator.methodcaller(INSTRUMENT_HOOK)(profile)
            assert calls[0] == {
                "app": "app",
                "http_capture_headers_server_request": [],
                "http_capture_headers_server_response": [],
            }
            assert calls[1:] == ["http"] * 3
            operator.methodcaller(UNINSTRUMENT_HOOK)(profile)
            assert calls[-4:] == ["fastapi-stop"] + ["http-stop"] * 3

    def test_guard_and_before_setup_order_required_no_late_fallback(self) -> None:
        """Guard and before setup order required no late fallback."""
        calls, _native, provider, modules = fixtures()
        with patch.dict(sys.modules, modules):
            setattr(provider, PRIVACY_FLAG, False)
            with pytest.raises(
                ValueError, match=r"^Early before-export source guard must be active first$"
            ):
                module().activate()
            setattr(provider, PRIVACY_FLAG, True)
            with (
                patch.dict(sys.modules, {"open_webui.utils.telemetry.setup": ModuleType("setup")}),
                pytest.raises(
                    ValueError,
                    match=r"^Native setup already imported; never allow late unsafe-hook fallback$",
                ),
            ):
                module().activate()
            assert calls == []
