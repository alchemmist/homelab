# Type stub for the container_resource_policy script pair.
#
# reconcile_pods.py is a script sibling under
# ansible/roles/container_resource_policy/files/ and is resolved at runtime
# because Python puts the script directory on sys.path; the mypy pass needs
# the same names, so this stub mirrors the module's public surface exactly.
# The TypedDict shapes are copied verbatim from reconcile_pods.py.

import os
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal, NotRequired, TypedDict

class OwnerReference(TypedDict):
    kind: str
    uid: str
    name: str
    controller: NotRequired[bool]

class Metadata(TypedDict):
    namespace: str
    name: str
    uid: str
    ownerReferences: NotRequired[list[OwnerReference]]
    annotations: NotRequired[dict[str, str]]
    deletionTimestamp: NotRequired[str]

class Container(TypedDict):
    name: str
    image: NotRequired[str]
    resources: NotRequired[dict[str, dict[str, object]]]

class PodSpec(TypedDict, total=False):
    nodeName: str
    nodeSelector: dict[str, str]
    containers: list[Container]
    initContainers: list[Container]
    restartPolicy: str

class PodStatus(TypedDict, total=False):
    phase: str
    conditions: list[dict[str, str]]

class Pod(TypedDict):
    metadata: Metadata
    spec: NotRequired[PodSpec]
    status: NotRequired[PodStatus]

class ResourceProfile(TypedDict):
    requests: dict[str, object]
    limits: dict[str, object]
    removeCpuLimit: NotRequired[bool]

class Profile(TypedDict):
    namespace: str
    ownerKind: str
    ownerPattern: str
    containers: dict[str, ResourceProfile]
    nodeSelector: NotRequired[dict[str, str]]

CONTAINER_KINDS: tuple[Literal["containers"], Literal["initContainers"]]
RESOURCE_MODES: tuple[Literal["requests"], Literal["limits"]]

def quantity(value: object) -> Decimal: ...
def positive(value: object) -> bool: ...
def load_profiles(path: str | os.PathLike[str]) -> list[Profile]: ...
def matching_profile(pod: Pod, profiles: Sequence[Profile]) -> Profile | None: ...
def owner(pod: Pod) -> OwnerReference | None: ...

class Client:
    def __init__(self, kubectl: str, kubeconfig: str) -> None: ...
    def pods(self) -> list[Pod]: ...
