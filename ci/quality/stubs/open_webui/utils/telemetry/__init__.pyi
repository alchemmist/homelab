# Typed stubs of the open_webui telemetry surface the canaries exercise.
#
# The pinned runtime images install the open-webui application; the gate venv
# never does. Only the natively invoked surface is mirrored in the reviewed
# stub shape used for the PIL/boto3/psycopg/opentelemetry stubs; the factory
# module lives in open_webui.utils.telemetry.instrumentors.

from collections.abc import Mapping

__all__ = ["HttpOTLPSpanExporter", "instrumentors"]


class RequestsSession:
    headers: Mapping[str, str]


class HttpOTLPSpanExporter:
    def __init__(self, *args: object, **kwargs: object) -> None: ...
    _session: RequestsSession
