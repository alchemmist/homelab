"""Tests for the graph annotation and validated render-path contract."""

from __future__ import annotations

import copy
import json
import struct
import unittest
import zlib
from typing import cast

import pytest
from graph_contract import (
    GraphError,
    canonical,
    parse_annotation,
    render_path,
    resolve,
    validate_png,
)

ONSET_BEFORE_SECONDS = 1800
ONSET_AFTER_SECONDS = 300
SHA256_HEX_CHARS = 64
GREEK_ALPHA = "\u03b1"


def graph(**changes: object) -> dict[str, object]:
    """Build one minimal valid graph spec with optional field overrides."""
    return {
        "id": "primary",
        "title": "Latency",
        "dashboard_uid": "service-health",
        "panel_id": 12,
        "variables": {"service": {"label": "service"}},
        **changes,
    }


def annotation(graphs: list[dict[str, object]] | None = None, **changes: object) -> str:
    """Encode one dashboard annotation payload with optional overrides."""
    return json.dumps({"version": 1, "graphs": graphs or [graph()], **changes})


def png(width: int = 1200, height: int = 600, pixels: bytes | None = None) -> bytes:
    """Assemble one structurally valid PNG with the requested dimensions."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        """Emit one CRC-checked PNG chunk."""
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(
            b"IDAT",
            zlib.compress(pixels if pixels is not None else b"\0" * ((width * 3 + 1) * height)),
        )
        + chunk(b"IEND", b"")
    )


class GraphContractTests(unittest.TestCase):
    """Validate graph specs are resolved, revalidated and rendered offline."""

    def test_missing_is_compatible(self) -> None:
        """An absent annotation parses as no graphs at all."""
        assert parse_annotation(None) == []

    def test_order_and_defaults(self) -> None:
        """Graphs keep their given order with reviewed default windows."""
        specs = parse_annotation(annotation([graph(), graph(id="context", panel_id=18)]))
        assert [s["id"] for s in specs] == ["primary", "context"]
        assert specs[0]["before_seconds"] == ONSET_BEFORE_SECONDS
        assert specs[0]["after_seconds"] == ONSET_AFTER_SECONDS

    def test_strict_contract(self) -> None:
        """Every contract violation fails closed instead of half-validating."""
        bad = ["", "{}", "[]", '{"version":1,"version":1,"graphs":[]}']
        bad += [annotation(version=True), annotation(version=2), annotation([graph(), graph()])]
        bad += [
            annotation([graph(panel_id=True)]),
            annotation([graph(dashboard_uid="../secret")]),
            annotation([graph(variables={"service": {"url": "https://evil"}})]),
            annotation([graph(before_seconds=604800)]),
            annotation([graph(title="bad\nlabel")]),
            annotation([graph() for _ in range(17)]),
            " " * 32769,
        ]
        for raw in bad:
            with self.subTest(raw=raw[:80]), pytest.raises(GraphError):
                parse_annotation(raw)

    def request(self, **changes: object) -> dict[str, object]:
        """Resolve one graph with default timing plus the given overrides."""
        args: dict[str, object] = {
            "starts_at": "2026-11-08T12:00:00Z",
            "observed_at": "2026-11-08T12:02:00Z",
        }
        args.update(changes)
        return resolve(graph(), {"service": "api &worker/" + GREEK_ALPHA}, **args)

    def test_time_and_variable_encoding(self) -> None:
        """The window covers 32 minutes and variables survive URL encoding."""
        req = self.request()
        assert cast("int", req["to_ms"]) - cast("int", req["from_ms"]) == 32 * 60000
        assert req["mode"] == "onset"
        path = render_path(req)
        assert path.startswith("/render/d-solo/service-health/_?")
        assert "var-service=api+%26worker%2F%CE%B1" in path
        assert "tz=UTC" in path

    def test_ongoing_and_spi_onset(self) -> None:
        """Ongoing mode follows observation time; SPI pins the onset window."""
        req = self.request(observed_at="2026-11-08T13:00:00Z")
        spi = self.request(observed_at="2026-11-08T13:00:00Z", purpose="spi")
        assert req["mode"] == "ongoing"
        assert spi["mode"] == "onset"
        to_ms = cast("int", spi["to_ms"])
        from_ms = cast("int", spi["from_ms"])
        assert to_ms - from_ms == 35 * 60000
        assert req["digest"] != spi["digest"]

    def test_resolved(self) -> None:
        """Resolved status must confirm resolution happened within the window."""
        req = self.request(status="resolved", ends_at="2026-11-08T12:01:00Z")
        assert req["mode"] == "resolved"
        with pytest.raises(GraphError):
            self.request(status="resolved", ends_at="2026-11-08T12:03:00Z")

    def test_missing_label_never_all(self) -> None:
        """Blank or catch-all labels never resolve to an unfiltered query."""
        for value in (None, "", " ", "All", "$__all", ".*", 123):
            with self.subTest(value=value), pytest.raises(GraphError):
                resolve(
                    graph(),
                    {"service": value},
                    starts_at="2026-11-08T12:00:00Z",
                    observed_at="2026-11-08T12:02:00Z",
                )

    def test_digest_deterministic_and_isolated(self) -> None:
        """Identical inputs share a digest; observation time isolates them."""
        assert self.request() == self.request()
        assert (
            self.request()["digest"] != self.request(observed_at="2026-11-08T12:03:00Z")["digest"]
        )
        assert canonical({"b": 1, "a": 2}) == canonical({"a": 2, "b": 1})

    def test_timestamp_rejections(self) -> None:
        """Malformed or stale timestamps never reach the renderer."""
        for value in ("bad", "2026-11-08T12:00:00", "2026-11-08T11:00:00Z", None):
            with self.subTest(value=value), pytest.raises(GraphError):
                self.request(observed_at=value)

    def test_render_revalidates_untrusted_request(self) -> None:
        """Tainted requests are rejected by the renderer itself."""
        for key, value in [
            ("dashboard_uid", "http://evil"),
            ("width", 100000),
            ("from_ms", -1),
            ("variables", {"x": "All"}),
        ]:
            req = copy.deepcopy(self.request())
            req[key] = value
            with self.subTest(key=key), pytest.raises(GraphError):
                render_path(req)

    def test_valid_png(self) -> None:
        """A valid PNG yields dimensions, size and a sha256 hex digest."""
        data = png()
        result = validate_png(data)
        assert (result["width"], result["height"]) == (1200, 600)
        assert result["size"] == len(data)
        assert len(str(result["sha256"])) == SHA256_HEX_CHARS

    def test_invalid_pngs(self) -> None:
        """Structural, size and payload tampering is rejected."""
        good = png()
        for data in (
            b"<html>Login</html>",
            good[:-1],
            good + b"extra",
            good[:40] + b"x" + good[41:],
            png(width=1),
            png(pixels=b"\0" * (1200 * 600 * 6)),
            png(pixels=b"\xff" * (3601 * 600)),
            b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024),
        ):
            with self.subTest(size=len(data)), pytest.raises(GraphError):
                validate_png(data)


if __name__ == "__main__":
    unittest.main()
