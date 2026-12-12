"""Minimal typing surface for the two reviewed inventory library modules.

Both library modules construct AnsibleModule against statically known
argument specs and only use the documented success/failure/probe
methods, so this surface intentionally models exactly those calls.
"""

from collections.abc import Mapping, Sequence


class AnsibleModule:
    """The subset of Ansible's module API the inventory libraries rely on."""

    params: Mapping[str, object]
    check_mode: bool

    def __init__(
        self,
        argument_spec: Mapping[str, Mapping[str, object]],
        supports_check_mode: bool = ...,
        **kwargs: object,
    ) -> None: ...

    def fail_json(self, msg: str, **kwargs: object) -> None: ...

    def exit_json(self, **kwargs: object) -> None: ...

    def run_command(
        self,
        args: Sequence[str],
        *,
        handle_exceptions: bool = ...,
        environ_update: Mapping[str, str] = ...,
    ) -> tuple[int, str, str]: ...

    def backup_local(self, path: str) -> str: ...

    def add_cleanup_file(self, path: str) -> None: ...

    def atomic_move(
        self, source: str, destination: str, keep_dest_attrs: bool = ...
    ) -> None: ...
