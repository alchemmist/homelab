# Typed stub of the mounted `open_webui_source_profile` companion module.
#
# The canary images load scripts/otel-open-webui-source-profile.py as this
# top-level module next to the entry script; the gate venv never has it
# importable, so this mirrors the single activation entry.

def activate() -> None: ...
