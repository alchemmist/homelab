"""Native-runtime regressions; skipped when the optional pinned runtime is absent.

Byte-bound accounting selects the ACCOUNTING_MODE_KEY
environment key and native mode, the native fixture runs
MODEL_POOL_SIZE isolated model requests, and one byte past
the byte-bound cap charges exactly BYTE_BOUND_OVER_LIMIT_TOKENS
tokens.
"""

import concurrent.futures
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch

import local_token_counter as lc
import pytest
from core import Failure
from integrations import Model
from local_token_counter import MAX_BYTES, LocalCounter

ACCOUNTING_MODE_KEY = "SPI_TOKEN_ACCOUNTING_MODE"
MODEL_POOL_SIZE = 24
BYTE_BOUND_OVER_LIMIT_TOKENS = 30001


@unittest.skipUnless(Path("/opt/spi-tokenizer/tokenizer.json").exists(), "optional pinned runtime")
class Lifecycle(unittest.TestCase):
    """Native tokenizer warm-cache and contract regressions."""

    def test_retained_models_and_request_isolation(self) -> None:
        """The warm tokenizer is process-wide and request accounting isolated."""
        mode = {ACCOUNTING_MODE_KEY: "local-qwen-v1"}
        with patch.dict(os.environ, mode):
            models = [Model(Mock(), "unused") for _ in range(MODEL_POOL_SIZE)]
        assert len({id(cast("lc.LocalCounter", m.counter).tokenizer) for m in models}) == 1
        bodies = [
            {
                "model": "qwen3.8-27b",
                "messages": [
                    {"role": "system", "content": "system"},
                    {"role": "user", "content": ("hello " + str(i)) * 10},
                ],
                "chat_template_kwargs": {"enable_thinking": False},
                "max_tokens": 768,
                "response_format": {},
            }
            for i in range(MODEL_POOL_SIZE)
        ]
        expected = [
            cast("lc.LocalCounter", m.counter).reservation(b)
            for m, b in zip(models, bodies, strict=True)
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            actual = list(
                pool.map(
                    lambda pair: cast("lc.LocalCounter", pair[0].counter).reservation(pair[1]),
                    zip(models, bodies, strict=True),
                )
            )
        assert actual == expected
        body = bodies[0]
        messages = cast("list[dict[str, object]]", body["messages"])
        messages[0]["content"] = ""
        messages[1]["content"] = "a" * (MAX_BYTES - 128)
        cast("lc.LocalCounter", models[0].counter).reservation(body)
        messages[1]["content"] = str(messages[1]["content"]) + "a"
        assert (
            cast("lc.LocalCounter", models[0].counter).reservation(body)
            == BYTE_BOUND_OVER_LIMIT_TOKENS
        )
        for m in models:
            cast("Mock", m.http.request).assert_not_called()

    def test_invalid_native_contract_before_recovery_or_http(self) -> None:
        """An invalid pinned native contract fails before any HTTP recovery."""
        mode = {ACCOUNTING_MODE_KEY: "local-qwen-v1"}
        for change in ("asset", "template", "library", "manifest"):
            with self.subTest(change=change), ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, mode))
                if change in ("asset", "template"):
                    pins = dict(lc.PINS)
                    pins["chat_template.jinja" if change == "template" else "tokenizer.json"] = (
                        "0" * 64
                    )
                    stack.enter_context(patch.object(lc, "PINS", pins))
                elif change == "library":
                    stack.enter_context(
                        patch(
                            "local_token_counter.importlib.metadata.version", return_value="0.0.0"
                        )
                    )
                else:
                    stack.enter_context(patch("local_token_counter.json.loads", return_value={}))
                http = Mock()
                store = Mock()
                with pytest.raises(Failure):
                    Model(http, "unused", store=store)
                http.request.assert_not_called()
                store.recover_on_start.assert_not_called()
                store.reserve_llm.assert_not_called()
        m = Model(Mock(), "unused")
        if m.counter is None:
            with patch.dict(os.environ, mode):
                m = Model(Mock(), "unused")
        base = {
            "model": "qwen3.8-27b",
            "messages": [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "u"},
            ],
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": 768,
            "response_format": {},
        }
        for key, value in [
            ("model", "wrong"),
            ("tools", []),
            ("chat_template_kwargs", {"enable_thinking": True}),
            ("messages", [{"role": "assistant", "content": "x"}]),
        ]:
            with pytest.raises(Failure):
                cast("lc.LocalCounter", m.counter).reservation({**base, key: value})
        cast("Mock", m.http.request).assert_not_called()

    def test_cached_native_does_not_bypass_validation(self) -> None:
        """A cached counter still validates every pin and root path."""
        LocalCounter()
        with pytest.raises(Failure):
            LocalCounter("/nonexistent/spi-tokenizer")
        with (
            patch("local_token_counter.PINS", {"tokenizer.json": "0" * 64}),
            pytest.raises(Failure),
        ):
            LocalCounter()
