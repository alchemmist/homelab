# Typed surface of the authentik 2026.8.6 core models exercised by the
# rustfs unified identity verifier: user/application/group lookups and
# the application attributes the captured-state contract reads.

from typing import ClassVar

from authentik._managers import _Manager

class User:
    is_superuser: bool
    objects: ClassVar[_Manager[User]]
    username: object
    uuid: object

class Application:
    objects: ClassVar[_Manager[Application]]
    pk: object
    slug: object
    name: object
    provider: object
    policy_engine_mode: object
    meta_launch_url: object
    def delete(self) -> None: ...

class Group:
    objects: ClassVar[_Manager[Group]]
    name: object
