"""Exercise the shared Muse gate without connecting to a deployed service."""

import io
import json
import runpy
import subprocess
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/vllm"
GATE = runpy.run_path(str(CHART / "files/muse_gate.py"))


def test_shared_pool() -> None:
    """The gateway budgets must fit in the rendered pool without tripling it."""
    docs = yaml.safe_load_all(
        subprocess.check_output(
            ["helm", "template", "vllm", str(CHART), "--set", "museVllm=false"],
            text=True,
        )
    )
    deploy = next(
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "muse"
    )
    backend, gate = deploy["spec"]["template"]["spec"]["containers"]
    args = backend["args"]
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert float(args[args.index("--gpu-memory-utilization") + 1]) <= 0.84
    assert gate["ports"][0]["containerPort"] == 8000
    assert "--kv-unified" in args
    slots = int(args[args.index("--parallel") + 1])
    pool = int(args[args.index("--ctx-size") + 1])
    assert slots == 3
    assert int(args[args.index("--kv-unified-per-slot") + 1]) == pool
    values = yaml.safe_load((ROOT / "deploy/platform/litellm/values.yaml").read_text())
    routes = {m["model_name"]: m for m in values["proxy_config"]["model_list"]}
    for name in ["muse-auto", "muse-turbo"]:
        route = routes[name]
        assert route["litellm_params"]["model"] == "openai/" + name
        info = route["model_info"]
        budget = info["max_input_tokens"] + info["max_output_tokens"]
        if name == "muse-auto":
            assert slots * budget <= pool
        else:
            assert budget == pool


def test_gate_drains_and_resumes() -> None:
    """No fourth concurrent job, no starvation or interleaving across a stream."""
    gate = GATE["Admission"]()
    started = threading.Event()
    release = threading.Event()

    def run(auto: bool) -> bool:
        with gate.acquire(lambda: False, auto=auto):
            if not auto:
                started.set()
                assert release.wait(5)
            return auto

    with ThreadPoolExecutor(2) as executor:
        with (
            gate.acquire(lambda: False, auto=True),
            gate.acquire(lambda: False, auto=True),
            gate.acquire(lambda: False, auto=True),
        ):
            with (
                pytest.raises(TimeoutError),
                gate.acquire(lambda: False, auto=True, timeout=0),
            ):
                pytest.fail("Fourth request admitted")
            exclusive = executor.submit(run, False)
            with gate.changed:
                assert gate.changed.wait_for(lambda: len(gate.queue) == 1, timeout=2)
            later = executor.submit(run, True)
            assert not started.is_set()
        assert started.wait(2)
        assert not later.done()
        release.set()
        assert not exclusive.result(timeout=2)
        assert later.result(timeout=2)
    assert gate.used == 0
    assert not gate.queue


def test_prompt_budget() -> None:
    """Use tokenized templates rather than approximate text length."""

    class Response(io.BytesIO):
        status = 200

    @contextmanager
    def upstream(path: str, data: object) -> Iterator[io.BytesIO]:
        result = (
            {"prompt": "formatted"}
            if path == "/apply-template"
            else {"tokens": [1] * count}
        )
        response = Response(json.dumps(result).encode())
        yield response

    handler = SimpleNamespace(path="/v1/chat/completions", upstream=upstream)
    budget = GATE["Handler"].budget
    request: dict[str, object] = {"messages": [{"role": "user", "content": "hello"}]}
    count = 32768
    budget(handler, request, auto=True)
    assert request["max_tokens"] == 8192
    count += 1
    with pytest.raises(ValueError, match="32768"):
        budget(handler, request, auto=True)
    with pytest.raises(ValueError, match="8192"):
        budget(handler, dict(request, max_completion_tokens=8193), auto=True)
    budget(handler, request, auto=False)


def test_vllm_backend() -> None:
    """The tested backport, private listener and both weight sets travel together."""
    docs = yaml.safe_load_all(
        subprocess.check_output(["helm", "template", "vllm", str(CHART)], text=True)
    )
    deploy = next(
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "muse"
    )
    spec = deploy["spec"]["template"]["spec"]
    backend, gate = spec["containers"]
    args = backend["args"]
    assert not spec["enableServiceLinks"]
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert float(args[args.index("--gpu-memory-utilization") + 1]) <= 0.84
    assert args[args.index("--port") + 1] == "8001"
    assert json.loads(args[args.index("--speculative-config") + 1]) == {
        "method": "dflash",
        "model": "/assistant",
        "num_speculative_tokens": 7,
    }
    assert gate["env"] == [{"name": "MUSE_ENGINE", "value": "vllm"}]
    mounts = {m["mountPath"]: m for m in backend["volumeMounts"]}
    for path in ["/runtime", "/int4", "/assistant"]:
        assert mounts[path]["readOnly"]


def test_vllm_token_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use vLLM chat tokenization with tools, not llama.cpp endpoints."""

    class Response(io.BytesIO):
        status = 200

    @contextmanager
    def upstream(path: str, data: object) -> Iterator[io.BytesIO]:
        assert path == "/tokenize"
        assert isinstance(data, dict) and data["tools"] == [{}]
        yield Response(json.dumps({"count": count}).encode())

    handler = SimpleNamespace(path="/v1/chat/completions", upstream=upstream)
    budget = GATE["Handler"].budget
    monkeypatch.setitem(budget.__globals__, "VLLM", True)
    request = {"messages": [{"role": "user", "content": "ok"}], "tools": [{}]}
    count = 32768
    budget(handler, request, auto=True)
    count += 1
    with pytest.raises(ValueError, match="32768"):
        budget(handler, request, auto=True)
