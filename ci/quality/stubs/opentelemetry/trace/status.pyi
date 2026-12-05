from enum import Enum

class StatusCode(Enum):
    UNSET = 0
    OK = 1
    ERROR = 2

class Status:
    def __init__(
        self,
        status_code: StatusCode = ...,
        description: str | None = None,
    ) -> None: ...
    @property
    def status_code(self) -> StatusCode: ...
    @property
    def status_description(self) -> str | None: ...
