# Typed stub of `PIL.features`, mirroring the surface the nature builder queries.
#
# `features.version` returns None for an unsupported codec; the manifest records
# that None honestly, exactly as Pillow 13.0.0 spells the return type.

def version(feature: str) -> str | None: ...
