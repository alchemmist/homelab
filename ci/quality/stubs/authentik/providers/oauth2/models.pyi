# Typed surface of the authentik 2026.8.6 oauth2 provider models: the
# native rustfs provider and its policy scope mapping are pinned by name.

from typing import Any, ClassVar

class OAuth2Provider:
    objects: ClassVar[Any]

class ScopeMapping:
    objects: ClassVar[Any]
    expression: str
