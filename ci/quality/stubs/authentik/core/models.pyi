# Typed surface of the authentik 2026.8.6 core models exercised by the
# rustfs unified identity verifier: user/application/group lookups and
# the application attributes the captured-state contract reads.

from typing import Any, ClassVar

class User:
    objects: ClassVar[Any]

class Application:
    objects: ClassVar[Any]

class Group:
    objects: ClassVar[Any]
