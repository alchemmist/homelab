# Typed surface of the authentik 2026.8.6 flow model used by the rustfs
# unified identity verifier; only the default-slug pin lookup is exercised.

from typing import ClassVar

from authentik._managers import _Manager

class Flow:
    objects: ClassVar[_Manager[Flow]]
    slug: object

class FlowStageBinding:
    objects: ClassVar[_Manager[FlowStageBinding]]
    target: Flow
    invalid_response_action: str
    def delete(self) -> None: ...
