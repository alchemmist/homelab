# Typed surface of the authentik 2026.8.6 proxy provider model: the
# dedicated rustfs browser provider is created and rolled back via it.

from typing import Any, ClassVar

class ProxyProvider:
    objects: ClassVar[Any]
    pk: Any
    backchannel_application: Any
    def set_oauth_defaults() -> None: ...
    def save() -> None: ...
    def delete() -> None: ...
