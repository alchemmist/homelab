# Typed surface of the authentik 2026.8.6 policy binding model; the
# verifier snapshots and restores the application binding rows in order.

from typing import ClassVar

from authentik._managers import _Manager

class PolicyBinding:
    objects: ClassVar[_Manager[PolicyBinding]]
    pk: object
    policy_id: object
    enabled: bool
    negate: bool
