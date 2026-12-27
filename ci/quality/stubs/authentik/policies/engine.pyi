from authentik.core.models import User
from authentik.flows.models import FlowStageBinding

class _Request:
    context: dict[str, object]

class PolicyEngine:
    def __init__(self, binding: FlowStageBinding, user: User) -> None: ...
    use_cache: bool
    request: _Request
    passing: bool
    def build(self) -> None: ...
