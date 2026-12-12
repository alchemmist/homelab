"""Typed subset of rendered Kubernetes fields consumed by the vm105 placement tests.

This describes the test boundary, not the complete Kubernetes schema. The
separate offline kubeconform check validates complete rendered objects.
"""

from __future__ import annotations

from typing import TypedDict


class Node(TypedDict, total=False):
    """Fields read by the placement-only boundary tests."""

    kind: str
    name: str
    metadata: Node
    spec: Node
    template: Node
    replicas: int
    strategy: Node
    nodeSelector: dict[str, str]
    hostAliases: list[Node]
    automountServiceAccountToken: bool
    containers: list[Node]
    env: list[Node]
    value: str
    volumes: list[Node]
    persistentVolumeClaim: Node
    hostPath: Node
    jobTemplate: Node
    affinity: Node
