from typing import ClassVar

from authentik._managers import _Manager

class ExpressionPolicy:
    objects: ClassVar[_Manager[ExpressionPolicy]]
    pk: object
    def delete(self) -> None: ...
