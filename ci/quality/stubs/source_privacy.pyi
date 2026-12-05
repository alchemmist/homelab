# Typed stub of the mounted `source_privacy` companion module.
#
# The canary images load scripts/otel-sdk-source-privacy.py as this top-level
# module next to the entry script; the gate venv never has it importable, so
# this mirrors the single activation entry in the reviewed stub shape.

def activate() -> None: ...
