# Typed stub of the open_webui telemetry setup submodule the canaries patch.

from open_webui.utils.telemetry import HttpOTLPSpanExporter as HttpOTLPSpanExporter

__all__ = ["HttpOTLPSpanExporter", "setup"]

def setup(app: object, db_engine: object) -> None: ...
