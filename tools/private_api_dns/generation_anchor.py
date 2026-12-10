"""Independent generation high-water readback; not a distributed serving lock."""


class ConfigMapAnchor:
    def __init__(self, name, namespace, uid, get, patch):
        if not all((name, namespace, uid)):
            raise ValueError("ANCHOR_IDENTITY_REQUIRED")
        self.name, self.namespace, self.uid = name, namespace, uid
        self.get = get
        self.patch = patch

    def _verify(self, obj, expected):
        m = obj["metadata"]
        rv = m.get("resourceVersion")
        if (
            obj.get("kind") != "ConfigMap"
            or (m.get("name"), m.get("namespace"), m.get("uid"))
            != (self.name, self.namespace, self.uid)
            or m.get("deletionTimestamp")
            or not isinstance(rv, str)
            or not rv
        ):
            raise ValueError("ANCHOR_IDENTITY_DRIFT")
        if obj.get("data") != {"generation": str(expected)}:
            raise ValueError("ANCHOR_FLOOR_MISMATCH")
        return rv

    def check(self, expected):
        return self._verify(self.get(), expected)

    def advance(self, previous, next_floor):
        if type(next_floor) is not int or not previous < next_floor < 2**63:
            raise ValueError("NON_MONOTONIC_ANCHOR")
        rv = self.check(previous)
        ops = [
            {"op": "test", "path": path, "value": value}
            for path, value in [
                ("/metadata/uid", self.uid),
                ("/metadata/resourceVersion", rv),
                ("/data/generation", str(previous)),
            ]
        ]
        ops.append(
            {"op": "replace", "path": "/data/generation", "value": str(next_floor)}
        )
        self._verify(self.patch(ops), next_floor)
