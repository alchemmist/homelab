"""Independent generation high-water readback; not a distributed serving lock."""

from collections.abc import Callable, Mapping
from typing import cast

GetFn = Callable[[], "Mapping[str, object]"]
PatchFn = Callable[["list[dict[str, str]]"], "Mapping[str, object]"]


class ConfigMapAnchor:
    """Verify a ConfigMap floor through injected get/patch seams."""

    def __init__(self, name: str, namespace: str, uid: str, get: "GetFn", patch: "PatchFn") -> None:
        """Bind the anchor to one reviewed ConfigMap identity and its seams."""
        if not all((name, namespace, uid)):
            msg = "ANCHOR_IDENTITY_REQUIRED"
            raise ValueError(msg)
        self.name, self.namespace, self.uid = name, namespace, uid
        self.get = get
        self.patch = patch

    def _verify(self, obj: "Mapping[str, object]", expected: int) -> str:
        m = cast("Mapping[str, object]", obj["metadata"])
        rv = m.get("resourceVersion")
        if (
            obj.get("kind") != "ConfigMap"
            or (m.get("name"), m.get("namespace"), m.get("uid"))
            != (self.name, self.namespace, self.uid)
            or m.get("deletionTimestamp")
            or not isinstance(rv, str)
            or not rv
        ):
            msg = "ANCHOR_IDENTITY_DRIFT"
            raise ValueError(msg)
        if obj.get("data") != {"generation": str(expected)}:
            msg = "ANCHOR_FLOOR_MISMATCH"
            raise ValueError(msg)
        return rv

    def check(self, expected: int) -> str:
        """Verify the current floor against the expected generation."""
        return self._verify(self.get(), expected)

    def advance(self, previous: int, next_floor: int) -> str:
        """Raise the floor through a tested, monotonic resourceVersion patch."""
        if type(next_floor) is not int or not previous < next_floor < 2**63:
            msg = "NON_MONOTONIC_ANCHOR"
            raise ValueError(msg)
        rv = self.check(previous)
        ops: list[dict[str, str]] = [
            {"op": "test", "path": path, "value": value}
            for path, value in [
                ("/metadata/uid", self.uid),
                ("/metadata/resourceVersion", rv),
                ("/data/generation", str(previous)),
            ]
        ]
        ops.append({"op": "replace", "path": "/data/generation", "value": str(next_floor)})
        return self._verify(self.patch(ops), next_floor)
