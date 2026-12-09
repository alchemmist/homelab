"""Tests for the local token counter used by SPI triage.

The fixture tokenizer reports PROXY_TOKENS raw proxy tokens
per encode call.
"""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict, cast
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest
from core import Failure
from local_token_counter import LocalCounter, configured_counter, render

PROXY_TOKENS = 10


class CounterBody(TypedDict):
    """Canonical request before a test injects an invalid field."""

    model: str
    messages: list[dict[str, str]]
    chat_template_kwargs: dict[str, bool]
    max_tokens: int


class CounterContract(unittest.TestCase):
    """Tests for the local token counter contract."""

    def body(self) -> CounterBody:
        """Return the canonical request body fixture."""
        return {
            "model": "qwen3.8-27b",
            "messages": [
                {"role": "system", "content": " s "},
                {"role": "user", "content": " u "},
            ],
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": 768,
        }

    def test_render(self) -> None:
        """Verify the rendered prompt matches the golden output."""
        assert (
            render(self.body())
            == "<|im_start|>system\ns<|im_end|>\n<|im_start|>user\nu<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )

    def test_contract_and_size(self) -> None:
        """Verify every contract key and size bound."""
        for key, value in [
            ("model", "other"),
            ("tools", []),
            ("max_tokens", 1),
            ("chat_template_kwargs", {"enable_thinking": True}),
        ]:
            bad = dict(self.body())
            bad[key] = value
            with pytest.raises(Failure):
                render(bad)
        body = self.body()
        body["messages"][1]["content"] = "a" * 524289
        with pytest.raises(Failure):
            render(body)

    def test_modes_and_missing_assets(self) -> None:
        """Verify accounting modes handle missing assets safely."""
        with patch.dict(os.environ, {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"}):
            assert configured_counter() is None
        with (
            patch.dict(os.environ, {"SPI_TOKEN_ACCOUNTING_MODE": "unknown"}),
            pytest.raises(Failure),
        ):
            configured_counter()
        with pytest.raises(Failure):
            LocalCounter("/nonexistent/spi-tokenizer")


class ProxyFloor(unittest.TestCase):
    """Tests for the proxy token-count floor."""

    def counter(self) -> LocalCounter:
        """Build a local counter instance.

        Test fixture: a fake tokenizer is injected without
        running __init__.
        """
        slot = "_tokenizer"
        counter = object.__new__(LocalCounter)
        fake = SimpleNamespace(encode=lambda *_args, **_kw: SimpleNamespace(ids=[1] * PROXY_TOKENS))
        setattr(counter, slot, fake)
        return counter

    def body(self, text: str, maximum: int = 2500) -> dict[str, object]:
        """Return a request body with the given text and cap."""
        return {
            "model": "qwen3.8-27b",
            "messages": [
                {"role": "system", "content": "s"},
                {"role": "user", "content": text},
            ],
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": maximum,
            "response_format": {},
        }

    def test_raw_floor_and_rounding(self) -> None:
        """Verify the raw floor and rounding rules."""
        for text in [" " * 100000 + "x", "a" * 60000, '😀\\"\n' * 1000] + [
            "x" * n for n in range(8)
        ]:
            for maximum in (768, 2500):
                body = self.body(text, maximum)
                actual = self.counter().reservation(body)
                assert actual >= (len(text) + 1 + 3) // 4 + maximum
                assert actual >= 10 + 2 + 256 + maximum
                assert actual == max(268, (len(text) + 4) // 4 + 256) + maximum

    def test_oversize_no_bpe_and_contract_not_masked(self) -> None:
        """Verify oversized inputs skip BPE and surface contract errors.

        An oversize body claims the whole 30k-token budget
        plus one; the fixture Mock replaces the tokenizer slot
        unused.
        """
        counter = self.counter()
        slot = "_tokenizer"
        setattr(counter, slot, Mock())
        body = self.body(" " * 600000)
        full_reservation = 30001
        assert counter.reservation(body) == full_reservation
        cast("Mock", getattr(counter, slot)).encode.assert_not_called()
        for key, value in [
            ("metadata", {}),
            ("tools", []),
            ("model", "bad"),
            ("chat_template_kwargs", {"enable_thinking": True}),
        ]:
            bad = dict(body)
            bad[key] = value
            with pytest.raises(Failure):
                counter.reservation(bad)
