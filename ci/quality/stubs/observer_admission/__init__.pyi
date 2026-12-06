"""Stubs for the pure Rancher admission retention guard."""


def retain_observer(
    original: object, allowed: "list[str]", roles: object, ttl: object
) -> "list[str]": ...


def authconfig_patch(original: object, settings: object) -> "list[dict[str, object]]": ...
