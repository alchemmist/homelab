import pytest

from tools.private_api_dns.natural_textfile_readback import observe


def row(value, source="a"):
    return {"metric": {"instance": source}, "value": [100, str(value)]}


def test_scrapes_may_lag_file_updates():
    stat = iter([10, 11, 12, 12])
    prom = iter([[row(9)], [row(10)], [row(10)], [row(11)]])
    assert observe(lambda: next(stat), lambda _: next(prom), pause=lambda _: None) == [
        10,
        11,
    ]


def test_duplicate_is_not_unique():
    with pytest.raises(ValueError, match="UNIQUE"):
        observe(lambda: 1, lambda _: [row(1), row(1, "b")])
