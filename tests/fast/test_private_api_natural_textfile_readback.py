"""Instant-value scraps must lag behind the reviewed textfile updates."""

from collections.abc import Mapping
from typing import TYPE_CHECKING

import pytest

from tools.private_api_dns.natural_textfile_readback import observe

if TYPE_CHECKING:
    from collections.abc import Iterator


def row(value: int, source: str = "a") -> Mapping[str, object]:
    """Build one instant-vector query row for the observed sample."""
    return {"metric": {"instance": source}, "value": [100, str(value)]}


def test_scrapes_may_lag_file_updates() -> None:
    stat: Iterator[int] = iter([10, 11, 12, 12])
    prom: Iterator[list[Mapping[str, object]]] = iter([[row(9)], [row(10)], [row(10)], [row(11)]])
    assert observe(lambda: next(stat), lambda _: next(prom), pause=lambda _: None) == [
        10,
        11,
    ]


def test_duplicate_is_not_unique() -> None:
    with pytest.raises(ValueError, match="UNIQUE"):
        observe(lambda: 1, lambda _: [row(1), row(1, "b")])
