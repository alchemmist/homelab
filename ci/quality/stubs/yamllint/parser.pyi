"""Minimal parser surface: stream tokens and comments of one YAML source."""

from collections.abc import Iterator


class Comment:
    """One comment token with its 1-based line number."""

    line_no: int

    def is_inline(self) -> bool: ...


class ScalarToken:
    """One scalar token with the same marks the yaml parser exposes."""

    style: str | None
    start_mark: _IndexMark
    end_mark: _IndexMark

    def __init__(self) -> None: ...


class _IndexMark:
    """A parser mark carrying the character index of the token boundary."""

    index: int

    def __init__(self) -> None: ...


class _Token:
    """One yielded token; block-scalar detection reads the current one."""

    curr: ScalarToken
    line_no: int

    def __init__(self) -> None: ...


def token_or_comment_generator(source: str) -> Iterator[_Token | Comment]: ...
