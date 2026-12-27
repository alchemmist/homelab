"""Check the offline Helm render contract for the PR Agent chart."""

import asyncio
import json
import runpy
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "pr-agent"
EXPECTED_FALLBACK_MODEL_COUNT = 2
EXPECTED_FALLBACK_MODEL = "openai/muse-glimmer-1.5-30b"
EXPECTED_REVIEW_MODEL = "openai/v-deepseek-uc"


class PrAgentChartTest(unittest.TestCase):
    """Require the reviewed webhook, model, and push-command pins."""

    def test_template_renders_webhook_and_local_model(self) -> None:
        """Pin the image, owner-selected model, local gateway and push boundaries."""
        rendered = subprocess.check_output(
            ["helm", "template", "pr-agent", str(CHART), "--namespace", "pr-agent"],
            text=True,
        )
        assert "pragent/pr-agent:0.50.0-github_app" in rendered
        assert EXPECTED_REVIEW_MODEL in rendered
        assert "http://litellm.llm.svc.cluster.local:4000/v1" in rendered
        assert "pr-agent.socrat.alchemmist.xyz" in rendered
        assert "github-webhook-secret" in rendered
        assert "readOnlyRootFilesystem: true" in rendered
        assert 'kubernetes.io/hostname: "socrat-5"' in rendered
        assert "CONFIG__LOG_LEVEL" in rendered
        assert 'value: "INFO"' in rendered
        assert "GUNICORN_WORKERS" in rendered
        assert 'value: "6"' in rendered
        assert "pr-agent-webhook-redelivery" in rendered
        assert "redeliver_webhooks.py" in rendered
        assert "CONFIG__AI_TIMEOUT" in rendered
        assert 'value: "7200"' in rendered
        assert "--timeout" in rendered
        assert '"0"' in rendered
        assert "CONFIG__FALLBACK_MODELS" in rendered
        fallback_at = next(
            i
            for i, line in enumerate(rendered.splitlines())
            if "name: CONFIG__FALLBACK_MODELS" in line
        )
        fallback_value = rendered.splitlines()[fallback_at + 1]
        assert fallback_value.count(EXPECTED_FALLBACK_MODEL) == EXPECTED_FALLBACK_MODEL_COUNT
        assert "CONFIG__MAX_MODEL_TOKENS" in rendered
        assert 'value: "24576"' in rendered
        assert 'value: "100"' in rendered
        assert 'value: "15"' in rendered
        assert "PR_REVIEWER__PUBLISH_OUTPUT_NO_SUGGESTIONS" in rendered
        assert "PR_REVIEWER__MAX_PREVIOUS_FINDINGS_CHARS" in rendered
        assert "CONFIG__SYSTEM_INSTRUCTIONS" in rendered
        assert "CONFIG__PATCH_EXTRA_LINES_BEFORE" in rendered
        assert 'value: "40"' in rendered
        assert "CONFIG__MAX_EXTRA_LINES_BEFORE_DYNAMIC_CONTEXT" in rendered
        assert 'value: "80"' in rendered
        assert "PR_REVIEWER__MINIMAL_MINUTES_FOR_INCREMENTAL_REVIEW" in rendered
        assert 'value: "10"' in rendered
        assert "PR_REVIEWER__ENABLE_LARGE_PR_CHUNKING" in rendered
        assert "PR_REVIEWER__INLINE_KEY_ISSUES" in rendered
        assert "PR_CODE_SUGGESTIONS__COMMITTABLE_CODE_SUGGESTIONS" in rendered
        assert "GITHUB_APP__HANDLE_PUSH_TRIGGER" in rendered
        assert "GITHUB_APP__PUSH_COMMANDS" in rendered
        assert "GITHUB__PUBLISH_AS_CHECK_RUN" in rendered
        check_at = next(
            i
            for i, line in enumerate(rendered.splitlines())
            if "GITHUB__PUBLISH_AS_CHECK_RUN" in line
        )
        assert '"false"' in rendered.splitlines()[check_at + 1]
        lines = rendered.splitlines()
        push_at = next(i for i, line in enumerate(lines) if "GITHUB_APP__PUSH_COMMANDS" in line)
        push_value = lines[push_at + 1]
        assert "/review" in push_value
        assert "/improve" not in push_value
        _review_model_contract(rendered)


EXPECTED_MODEL_SETTINGS = {
    "PR_REVIEWER__REQUIRE_ESTIMATE_EFFORT_TO_REVIEW": "false",
    "PR_REVIEWER__REQUIRE_FAILURE_MODES": "true",
    "PR_REVIEWER__PUBLISH_ERROR_DETAILS": "true",
    "PR_REVIEWER__ENABLE_REVIEW_LABELS_SECURITY": "false",
    "PR_REVIEWER__ENABLE_REVIEW_LABELS_EFFORT": "false",
    "CONFIG__MODEL": EXPECTED_REVIEW_MODEL,
    "GITHUB_APP__HANDLE_PUSH_TRIGGER": "true",
    "GITHUB_APP__PUSH_COMMANDS": '["/review -i"]',
    "CONFIG__CUSTOM_MODEL_MAX_TOKENS": "32768",
    "CONFIG__MAX_MODEL_TOKENS": "24576",
    "OPENAI__API_BASE": "http://litellm.llm.svc.cluster.local:4000/v1",
}


def _review_model_contract(rendered: str) -> None:
    """Check exact deployment env values and two local fallbacks, without a client."""
    deployments = [
        d
        for d in yaml.safe_load_all(rendered)
        if isinstance(d, dict)
        and d.get("kind") == "Deployment"
        and d.get("metadata", {}).get("name") == "pr-agent"
    ]
    assert len(deployments) == 1
    containers = deployments[0]["spec"]["template"]["spec"]["containers"]
    assert len(containers) == 1
    assert containers[0]["name"] == "pr-agent"
    settings: dict[str, str] = {}
    for name in [*EXPECTED_MODEL_SETTINGS, "CONFIG__FALLBACK_MODELS"]:
        matches = [entry for entry in containers[0]["env"] if entry["name"] == name]
        assert len(matches) == 1
        value: object = matches[0]["value"]
        assert isinstance(value, str)
        settings[name] = value
    for name, expected in EXPECTED_MODEL_SETTINGS.items():
        assert settings[name] == expected
    assert json.loads(settings["CONFIG__FALLBACK_MODELS"]) == (
        [EXPECTED_FALLBACK_MODEL] * EXPECTED_FALLBACK_MODEL_COUNT
    )


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("GITHUB_APP__HANDLE_PUSH_TRIGGER", "false"),
        ("GITHUB_APP__PUSH_COMMANDS", "[]"),
        ("CONFIG__MODEL", "openai/muse-glimmer-1.5-30b"),
        ("CONFIG__CUSTOM_MODEL_MAX_TOKENS", "131072"),
        ("CONFIG__MAX_MODEL_TOKENS", "131072"),
        ("OPENAI__API_BASE", "https://public.example/v1"),
        ("CONFIG__FALLBACK_MODELS", "[]"),
        (
            "CONFIG__FALLBACK_MODELS",
            json.dumps([EXPECTED_REVIEW_MODEL] * EXPECTED_FALLBACK_MODEL_COUNT),
        ),
        (
            "CONFIG__FALLBACK_MODELS",
            json.dumps(
                [EXPECTED_FALLBACK_MODEL] * EXPECTED_FALLBACK_MODEL_COUNT + [EXPECTED_REVIEW_MODEL]
            ),
        ),
    ],
)
def test_review_model_contract_rejects_drift(field: str, bad_value: str) -> None:
    """Reject context, gateway, model and mixed/empty fallback drift on synthetic YAML."""
    settings = {
        **EXPECTED_MODEL_SETTINGS,
        "CONFIG__FALLBACK_MODELS": json.dumps(
            [EXPECTED_FALLBACK_MODEL] * EXPECTED_FALLBACK_MODEL_COUNT
        ),
    }
    settings[field] = bad_value
    rendered = yaml.safe_dump(
        {
            "kind": "Deployment",
            "metadata": {"name": "pr-agent"},
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "name": "pr-agent",
                                "env": [
                                    {"name": name, "value": value}
                                    for name, value in settings.items()
                                ],
                            }
                        ]
                    }
                }
            },
        }
    )
    with pytest.raises(AssertionError):
        _review_model_contract(rendered)


def test_release_selects_only_existing_webhook_owner() -> None:
    """Preserve signature verification, image and redelivery; never trigger a webhook."""
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/pr-agent.yaml").read_text())
    helm = app["spec"]["source"]["helm"]

    def render(*settings: str) -> list[dict[str, object]]:
        args = [
            "helm",
            "template",
            helm["releaseName"],
            str(CHART),
            "-n",
            app["spec"]["destination"]["namespace"],
        ]
        for setting in settings:
            args.extend(["--set-string", setting])
        return list(yaml.safe_load_all(subprocess.check_output(args, text=True)))

    settings = [p["name"] + "=" + p["value"] for p in helm["parameters"]]
    baseline = render(*[s for s in settings if not s.startswith("publicWebHost=")])
    active = render(*settings)

    def ingress(docs: list[dict[str, object]]) -> dict[str, object]:
        """Pick the Ingress document from one render."""
        return next(d for d in docs if d and d["kind"] == "Ingress")

    owner = ingress(active)
    owner_spec = cast("dict[str, object]", owner["spec"])
    (rule,) = cast("list[dict[str, object]]", owner_spec["rules"])
    catalog = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / "deploy/public-web/entrances.yaml").read_text()),
    )
    hosts = cast("dict[str, object]", catalog["hosts"])
    entrances = cast("dict[str, dict[str, object]]", hosts["pr-agent"])
    parameters = cast("list[dict[str, str]]", helm["parameters"])
    assert [p["value"] for p in parameters if p["name"] == "publicWebHost"] == [rule["host"]]
    assert entrances[cast("str", rule["host"])].get("route", "web") == "web"
    baseline_metadata = cast("dict[str, object]", ingress(baseline)["metadata"])
    labels = cast("dict[str, object]", baseline_metadata.setdefault("labels", {}))
    assert "homelab.alchemmist.xyz/public-web" not in labels
    labels["homelab.alchemmist.xyz/public-web"] = "true"
    assert active == baseline
    mismatched = [s for s in settings if not s.startswith("host=")]
    replaced = ingress(render(*mismatched, "host=unreviewed.invalid"))
    replaced_spec = cast("dict[str, object]", replaced["spec"])
    assert [r["host"] for r in cast("list[dict[str, object]]", replaced_spec["rules"])] == [
        "unreviewed.invalid"
    ]
    replaced_metadata = cast("dict[str, object]", replaced["metadata"])
    replaced_labels = cast("dict[str, object]", replaced_metadata.get("labels", {}))
    assert "homelab.alchemmist.xyz/public-web" not in replaced_labels


def _assert_server_only_service(docs: list[dict[str, object]]) -> None:
    """Evaluate the Service selector against pod labels, not CronJob metadata.

    An empty selector is not a server-only contract.
    """
    service = next(d for d in docs if d and d["kind"] == "Service")
    server = next(d for d in docs if d and d["kind"] == "Deployment")
    job = next(d for d in docs if d and d["kind"] == "CronJob")
    selector = cast("dict[str, object]", cast("dict[str, object]", service["spec"])["selector"])
    assert selector

    def selected(template: dict[str, object]) -> bool:
        metadata = cast("dict[str, object]", template.get("metadata", {}))
        labels = cast("dict[str, object]", metadata.get("labels", {}))
        return all(labels.get(key) == value for key, value in selector.items())

    server_spec = cast("dict[str, object]", server["spec"])
    server_template = cast("dict[str, object]", server_spec["template"])
    server_pod = cast("dict[str, object]", server_template["spec"])
    job_spec = cast("dict[str, object]", job["spec"])
    job_job_template = cast("dict[str, object]", job_spec["jobTemplate"])
    job_pod_template = cast(
        "dict[str, object]",
        cast("dict[str, object]", job_job_template["spec"])["template"],
    )
    assert selected(server_template)
    assert not selected(job_pod_template)
    service_spec = cast("dict[str, object]", service["spec"])
    assert service_spec["ports"] == [{"name": "http", "port": 80, "targetPort": "http"}]
    containers = cast("list[dict[str, object]]", server_pod["containers"])
    ports = cast("list[dict[str, object]]", containers[0]["ports"])
    assert {"name": "http", "containerPort": 3000} in ports


def test_service_selects_server_not_redelivery_pods() -> None:
    """Render locally; never execute the job or send webhook traffic.

    Top-level labels are harmless; only the nested pod labels
    affect routing.
    """
    docs = list(
        yaml.safe_load_all(
            subprocess.check_output(
                ["helm", "template", "pr-agent", str(CHART), "-n", "pr-agent"],
                text=True,
            )
        )
    )
    _assert_server_only_service(docs)
    job = next(d for d in docs if d and d["kind"] == "CronJob")
    job["metadata"]["labels"] = {"app": "pr-agent"}
    _assert_server_only_service(docs)
    job["spec"]["jobTemplate"]["spec"]["template"].setdefault("metadata", {})["labels"] = {
        "app": "pr-agent"
    }
    with pytest.raises(AssertionError):
        _assert_server_only_service(docs)


def test_redelivery_consumes_github_array_and_skips_successful_guids() -> None:
    """Exercise the shipped script against synthetic REST responses without network access."""
    failed = {
        "id": 1,
        "guid": "recovered",
        "event": "pull_request",
        "action": "opened",
        "status": "Failed",
        "delivered_at": "2020-01-01T00:00:00Z",
    }
    deliveries = [
        failed,
        {**failed, "id": 2, "status": "OK"},
        {**failed, "id": 3, "guid": "lost"},
    ]
    response = Mock(status=200)
    response.read.side_effect = [
        json.dumps(deliveries).encode(),
        b"",
        b"[]",
        b'{"data":[]}',
    ]
    with (
        patch.dict("sys.modules", jwt=Mock()),
        patch.dict("os.environ", GITHUB__APP_ID="fixture", GITHUB__PRIVATE_KEY="fixture"),
        patch("http.client.HTTPSConnection") as connection,
    ):
        connection.return_value.getresponse.return_value = response
        script = CHART / "files/redeliver_webhooks.py"
        runpy.run_path(str(script), run_name="__main__")
        runpy.run_path(str(script), run_name="__main__")
        with pytest.raises(ValueError, match="delivery array"):
            runpy.run_path(str(script), run_name="__main__")
        calls = connection.return_value.request.call_args_list
        assert [call.args[0] for call in calls] == ["GET", "POST", "GET", "GET"]
        assert calls[1].args[1] == "/app/hook/deliveries/3/attempts"


def test_review_slot_routing(tmp_path: Path) -> None:
    """Compete across independent workers sharing only the mounted state directory."""
    rendered = subprocess.check_output(["helm", "template", "pr-agent", str(CHART)], text=True)
    assert "routed_app:app" in rendered
    assert "CONFIG__OUTPUT_RUN_DETAILS" in rendered
    assert "claimName: pr-agent-routes" in rendered
    settings = Mock()
    settings.config.model = EXPECTED_REVIEW_MODEL
    settings.config.fallback_models = [EXPECTED_FALLBACK_MODEL] * 2
    github = Mock(context={"settings": settings})
    original = AsyncMock()

    class Handler:
        async def chat_completion(self, *_args: object, **_kwargs: object) -> None:
            return None

    def worker() -> SimpleNamespace:
        class Client(Handler):
            pass

        reviewer = Mock(run=original)
        modules = {
            "pr_agent.algo.ai_handlers.litellm_ai_handler": Mock(LiteLLMAIHandler=Client),
            "pr_agent.servers.github_app": github,
            "pr_agent.tools.pr_reviewer": Mock(PRReviewer=reviewer),
        }
        with patch.dict("sys.modules", modules):
            namespace = runpy.run_path(str(CHART / "files" / "routed_app.py"))
        reviewer.run.__globals__["_state"] = tmp_path
        return SimpleNamespace(**namespace)

    a, b = worker(), worker()
    key = a.review_key
    urls = [f"https://api.github.com/repos/Org/Repo/pulls/{i}" for i in range(1, 50)]
    first, extra, second, third, fourth, fifth = [
        url for url in urls if int(key(url)[:8], 16) % 5 < 2
    ][:6]
    with a.try_slot(key(first)) as primary, b.try_slot(key(extra)) as queued:
        assert queued[0] == 0
        assert primary[0] == 0
        with b.try_slot(key(first)) as duplicate:
            assert duplicate is None
        with b.try_slot(key(second)) as alternate:
            assert alternate[0] == 1
            with (
                a.try_slot(key(third)),
                b.try_slot(key(fourth)),
                a.try_slot(key(fifth)) as busy,
            ):
                assert busy is None
        with a.try_slot(key(third)) as reused:
            assert reused[0] == 1

    restarted = worker()
    manual = second.replace("api.github.com/repos/Org/Repo/pulls", "github.com/org/repo/pull")
    original.side_effect = RuntimeError("failed review")
    with pytest.raises(RuntimeError, match="failed review"):
        asyncio.run(restarted.routed_review(Mock(pr_url=manual)))
    assert [c.args for c in settings.set.call_args_list] == [
        ("CONFIG.MODEL", EXPECTED_FALLBACK_MODEL),
        ("CONFIG.FALLBACK_MODELS", [EXPECTED_REVIEW_MODEL] * 2),
        ("CONFIG.MODEL", EXPECTED_REVIEW_MODEL),
        ("CONFIG.FALLBACK_MODELS", [EXPECTED_FALLBACK_MODEL] * 2),
    ]
    with a.try_slot(key(second)) as released:
        assert released[0] == 1

    async def verify_backlog() -> None:
        async def hold(_review: object) -> None:
            await release.wait()

        release = asyncio.Event()
        original.reset_mock()
        original.side_effect = hold
        jobs = [
            asyncio.create_task(a.routed_review(Mock(pr_url=url)))
            for url in (first, extra, second, third, fourth, fifth)
        ]
        await asyncio.sleep(0)
        assert original.await_count == 5
        release.set()
        await asyncio.wait_for(asyncio.gather(*jobs), timeout=4)
        assert original.await_count == 6

    asyncio.run(verify_backlog())

    async def verify_chunks() -> None:
        active = 0

        async def predict(**_kwargs: object) -> None:
            nonlocal active
            active += 1
            assert active == 1
            await asyncio.sleep(0)
            active -= 1

        with a.try_slot(key(first)) as (slot, stack):
            models = (EXPECTED_REVIEW_MODEL, EXPECTED_FALLBACK_MODEL)
            complete = a.bounded_completion(predict, slot, stack, models)
            await asyncio.gather(*(complete(model=models[0]) for _ in range(10)))
            failed = AsyncMock(side_effect=RuntimeError("502 BadGatewayError"))
            complete = a.bounded_completion(failed, slot, stack, models)
            with pytest.raises(RuntimeError, match="502"):
                await complete(model=models[0])
            with pytest.raises(asyncio.TimeoutError):
                await complete(model=models[0])
            failed.side_effect = None
            await complete(model=models[1])
            assert failed.await_count == 2
            with (
                b.try_slot(key(second)),
                b.try_slot(key(third)),
                b.try_slot(key(fourth)) as busy,
            ):
                assert busy is None

    asyncio.run(verify_chunks())
