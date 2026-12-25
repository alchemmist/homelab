from typing import ClassVar

from authentik._managers import _Manager

class UserLoginStage:
    objects: ClassVar[_Manager[UserLoginStage]]
    session_duration: str
    remember_me_offset: str
    def delete(self) -> None: ...
    def save(self, *, update_fields: list[str]) -> None: ...
