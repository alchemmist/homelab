"""Native-runtime regressions; skipped when the optional pinned runtime is absent."""

import concurrent.futures
import os
import unittest
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch

import pytest
from core import Failure
from integrations import Model
from local_token_counter import MAX_BYTES, LocalCounter

LOCAL_ACCOUNTING_MODE = {"SPI_TOKEN_ACCOUNTING_MODE": "local-qwen-v1"}


@unittest.skipUnless(Path("/opt/spi-tokenizer/tokenizer.json").exists(), "optional pinned runtime")
class Lifecycle(unittest.TestCase):
    """Tests for local token model retention and isolation."""

    def test_retained_models_and_request_isolation(self) -> None:
        """Verify retained models are reused with strict request isolation.

        Once the byte ceiling is crossed, the body claims the
        full budget plus one.
        """
        http = Mock()
        with patch.dict(os.environ, LOCAL_ACCOUNTING_MODE):
            models = [Model(http, "unused") for _ in range(24)]
        tokenizers = []
        for m in models:
            counter = m.counter
            assert counter is not None
            tokenizers.append(cast("LocalCounter", counter).tokenizer)
        assert len({id(t) for t in tokenizers}) == 1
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
            for i in range(24)
        ]

        def reservation(model: Model, body: dict[str, object]) -> int:
            counter = model.counter
            assert counter is not None
            return cast("LocalCounter", counter).reservation(body)

        expected = [reservation(m, b) for m, b in zip(models, bodies, strict=True)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            actual = list(
                pool.map(
                    lambda pair: reservation(pair[0], pair[1]),
                    zip(models, bodies, strict=True),
                )
            )
        assert actual == expected
        body = bodies[0]
        messages = cast("list[dict[str, object]]", body["messages"])
        messages[0]["content"] = ""
        messages[1]["content"] = "a" * (MAX_BYTES - 128)
        reservation(models[0], body)
        messages[1]["content"] = str(messages[1]["content"]) + "a"
        full_reservation = 30001
        assert reservation(models[0], body) == full_reservation
        http.request.assert_not_called()

    def test_invalid_native_contract_before_recovery_or_http(self) -> None:
        """Verify invalid native contracts fail before recovery or HTTP."""
        from contextlib import ExitStack

        import local_token_counter as lc

        for change in ("asset", "template", "library", "manifest"):
            with self.subTest(change=change), ExitStack() as stack:
                stack.enter_context(patch.dict(os.environ, LOCAL_ACCOUNTING_MODE))
                if change in ("asset", "template"):
                    pins = dict(lc.PINS)
                    pins["chat_template.jinja" if change == "template" else "tokenizer.json"] = (
                        "0" * 64
                    )
                    stack.enter_context(patch.object(lc, "PINS", pins))
                elif change == "library":
                    stack.enter_context(
                        patch(
                            "local_token_counter.importlib.metadata.version",
                            return_value="0.0.0",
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
        http = Mock()
        m = Model(http, "unused")
        if m.counter is None:
            with patch.dict(os.environ, LOCAL_ACCOUNTING_MODE):
                m = Model(http, "unused")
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
        counter = m.counter
        assert counter is not None
        for key, value in [
            ("model", "wrong"),
            ("tools", []),
            ("chat_template_kwargs", {"enable_thinking": True}),
            ("messages", [{"role": "assistant", "content": "x"}]),
        ]:
            with pytest.raises(Failure):
                counter.reservation(dict(base, **{key: value}))
        http.request.assert_not_called()

    def test_cached_native_does_not_bypass_validation(self) -> None:
        """Verify a cached native counter still validates every request."""
        LocalCounter()
        with pytest.raises(Failure):
            LocalCounter("/nonexistent/spi-tokenizer")
        with (
            patch("local_token_counter.PINS", {"tokenizer.json": "0" * 64}),
            pytest.raises(Failure),
        ):
            LocalCounter()
