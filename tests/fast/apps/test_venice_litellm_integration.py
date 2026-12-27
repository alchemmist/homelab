"""Static gates for the secret-backed browser model; no cluster/network calls."""

import pathlib
import re
import unittest
from typing import cast, override

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]

EXPECTED_MAX_PARALLEL_REQUESTS = 5
EXPECTED_QUEUE_TIMEOUT = 180
REQUEST_TIMEOUT_SECONDS = 900


class VeniceLiteLLMIntegrationTests(unittest.TestCase):
    """Pin the Venice browser bridge and the existing Qwen route."""

    values: "dict[str, object]"
    models: "dict[str, dict[str, object]]"

    @override
    @classmethod
    def setUpClass(cls) -> None:
        """Load the deployed values once and index the model list by name."""
        loaded: object = yaml.safe_load((ROOT / "deploy/platform/litellm/values.yaml").read_text())
        cls.values = _g(loaded)
        proxy_config = _g(cls.values["proxy_config"])
        model_list = [_g(entry) for entry in _l(proxy_config["model_list"])]
        cls.models = {str(entry["model_name"]): entry for entry in model_list}

    def bridge_params(self) -> "dict[str, object]":
        """Return litellm params for the Venice browser bridge route."""
        return _g(self.models["v-deepseek-uc"]["litellm_params"])

    def test_routes_to_internal_browser_bridge(self) -> None:
        """Route Venice through the internal browser bridge."""
        params = self.bridge_params()
        assert "venice-deepseek" not in self.models
        assert params["model"] == "openai/venice-agentic-deepseek-v4.1-flash-uncensored"
        assert params["api_base"] == "http://venice-api.venice-api.svc.cluster.local:8080/v1"
        assert "api.venice.ai" not in params["api_base"]

    def test_credential_is_an_explicit_secret_reference(self) -> None:
        """Read the Venice credential only from the named bridge secret."""
        params = self.bridge_params()
        assert params["api_key"] == "os.environ/VENICE_BRIDGE_API_KEY"
        env = next(
            entry
            for entry in _l(self.values["extraEnvVars"])
            if _g(entry)["name"] == "VENICE_BRIDGE_API_KEY"
        )
        assert "value" not in _g(env)
        assert _g(_g(env)["valueFrom"])["secretKeyRef"] == {
            "name": "venice-bridge-upstream",
            "key": "api-key",
        }

    def test_single_browser_is_not_overloaded_or_replayed(self) -> None:
        """Keep one browser worker and disable request retries."""
        params = self.bridge_params()
        assert params["max_parallel_requests"] == EXPECTED_MAX_PARALLEL_REQUESTS
        chart_values: object = yaml.safe_load((ROOT / "charts/venice-api/values.yaml").read_text())
        browser = _g(_g(chart_values)["browserCandidate"])
        assert params["max_parallel_requests"] == browser["maxPendingRequests"]
        assert browser["queueTimeout"] == EXPECTED_QUEUE_TIMEOUT
        assert params["num_retries"] == 0
        assert params["timeout"] == REQUEST_TIMEOUT_SECONDS
        assert params["stream_timeout"] == REQUEST_TIMEOUT_SECONDS
        assert self.values["numWorkers"] == 1
        assert self.values["replicaCount"] == 1

    def test_static_model_catalog(self) -> None:
        """Expose only the bridge and two profiles on the same Muse server."""
        config = _g(self.values["proxy_config"])
        assert _g(config["general_settings"])["store_model_in_db"] is False
        assert len(_l(config["model_list"])) == 3
        assert set(self.models) == {"v-deepseek-uc", "muse-auto", "muse-turbo"}
        for name in ("muse-auto", "muse-turbo"):
            assert self.models[name]["litellm_params"] == {
                "model": f"openai/{name}",
                "api_base": "http://muse.llm.svc.cluster.local:8000/v1",
                "api_key": "os.environ/MUSE_API_KEY",
                "timeout": 7200,
                "stream_timeout": 7200,
            }

    def test_no_database_upgrade_or_synthetic_credit_billing(self) -> None:
        """Keep the image tag and leave migration and synthetic billing off."""
        assert not _g(self.values["migrationJob"])["enabled"]
        assert re.search(
            r"^eb6e7f61e4fa0fa1425461e4e92145c8eab73bef@sha256:[a-f0-9]{64}$",
            str(_g(self.values["image"])["tag"]),
        )
        info = _g(self.models["v-deepseek-uc"]["model_info"])
        assert info["input_cost_per_token"] == 0
        assert info["output_cost_per_token"] == 0


def _g(payload: object) -> "dict[str, object]":
    """Narrow one YAML mapping to a dict for direct assertions."""
    if not isinstance(payload, dict):
        failure = f"expected a mapping, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("dict[str, object]", payload)


def _l(payload: object) -> "list[object]":
    """Narrow one YAML sequence to a list for direct assertions."""
    if not isinstance(payload, list):
        failure = f"expected a list, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("list[object]", payload)


if __name__ == "__main__":
    unittest.main()
