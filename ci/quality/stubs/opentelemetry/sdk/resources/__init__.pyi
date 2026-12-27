from collections.abc import Mapping

class Resource:
    @staticmethod
    def create(attributes: Mapping[str, object]) -> "Resource": ...
    def __init__(
        self,
        attributes: Mapping[str, object],
        schema_url: str | None = None,
    ) -> None: ...
    @property
    def attributes(self) -> Mapping[str, object]: ...
    @property
    def schema_url(self) -> str: ...
