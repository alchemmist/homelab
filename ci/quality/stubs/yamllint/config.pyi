"""Configuration loaded by the YAML blob checker."""


class YamlLintConfig:
    """Rules read from a configuration file."""

    def __init__(self, *, file: str) -> None: ...
