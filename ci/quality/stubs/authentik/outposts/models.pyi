# Typed surface of the authentik 2026.8.6 outpost model: the verifier
# locks one pinned outpost row and reads or rewrites its provider set.

from typing import ClassVar

from authentik._managers import _Manager

class Outpost:
    objects: ClassVar[_Manager[Outpost]]
    pk: object
    managed: object
    type: object
    providers: _Manager[object]
