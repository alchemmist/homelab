"""Typed subset of rendered Kubernetes fields consumed by Tavrik acceptance tests.

This describes the test boundary, not the complete Kubernetes schema. The separate
offline kubeconform check validates complete rendered objects.
"""

from __future__ import annotations

from typing import TypedDict

IngressRule = TypedDict("IngressRule", {"from": list["Node"], "ports": list["Node"]})


class EgressRule(TypedDict):
    """One egress rule read by the tavrik migration policy contract."""

    to: list[Node]
    ports: list[Node]


class Node(TypedDict, total=False):
    """Fields read by the offline renderer and disposable runtime smoke."""

    kind: str
    name: str
    namespace: str
    type: str
    metadata: Node
    spec: Node
    template: Node
    strategy: Node
    selector: Node
    podSelector: Node
    namespaceSelector: Node
    egress: list[EgressRule]
    labels: dict[str, str]
    annotations: dict[str, str]
    matchLabels: dict[str, str]
    data: dict[str, str]
    replicas: int
    restartPolicy: str
    activeDeadlineSeconds: int
    backoffLimit: int
    accessModes: list[str]
    storageClassName: str
    nodeSelector: dict[str, str]
    resources: Node
    requests: Node
    limits: Node
    storage: str
    cpu: str
    memory: str
    containers: list[Node]
    initContainers: list[Node]
    image: str
    imagePullSecrets: list[Node]
    env: list[Node]
    envFrom: list[Node]
    value: str
    valueFrom: Node
    secretKeyRef: Node
    key: str
    command: list[str]
    args: list[str]
    volumes: list[Node]
    volumeMounts: list[Node]
    persistentVolumeClaim: Node
    claimName: str
    configMap: Node
    secret: Node
    secretName: str
    items: list[Node]
    defaultMode: int
    medium: str
    emptyDir: Node
    sizeLimit: str
    mountPath: str
    subPath: str
    readOnly: bool
    securityContext: Node
    runAsNonRoot: bool
    runAsUser: int
    runAsGroup: int
    fsGroup: int
    seccompProfile: Node
    allowPrivilegeEscalation: bool
    readOnlyRootFilesystem: bool
    capabilities: dict[str, list[str]]
    automountServiceAccountToken: bool
    hostNetwork: bool
    hostPID: bool
    shareProcessNamespace: bool
    ports: list[Node]
    targetPort: str
    port: str | int
    containerPort: int
    externalIPs: list[str]
    loadBalancerIP: str
    ingress: list[IngressRule]
    policyTypes: list[str]
    readinessProbe: Node
    livenessProbe: Node
    exec: Node
    http: Node
    paths: list[Node]
    backend: Node
    service: Node
    timeoutSeconds: int
    startupProbe: Node
    httpGet: Node
    scheme: str
    httpHeaders: list[dict[str, str]]
    host: str
    path: str
    tls: list[Node]
    rules: list[Node]
