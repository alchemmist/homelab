"""Check the native SDK delivery reader without accessing real certificates."""

import io
import json
import runpy
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch

import pytest

CHECK = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/otel-litellm-delivery-check.py")
)


def response(count: int) -> io.BytesIO:
    return io.BytesIO(
        json.dumps({"status": "success", "data": {"result": [{"value": [1, str(count)]}]}}).encode()
    )


@pytest.fixture
def reader() -> Iterator[tuple[Mock, Mock]]:
    opener = Mock()
    with (
        patch("ssl.create_default_context") as context,
        patch("urllib.request.build_opener", return_value=opener),
        patch("time.sleep"),
    ):
        yield opener.open, context.return_value


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError())


def test_dns_counts_and_observable_retries(
    reader: tuple[Mock, Mock], capsys: pytest.CaptureFixture[str]
) -> None:
    request, context = reader
    request.side_effect = [refused(), refused(), response(1), response(9), response(0)]
    CHECK["run"]("litellm-test")
    report = json.loads(capsys.readouterr().out)
    assert report["success"] and report["thanosConnectionRefusalsBeforeSuccess"] == 2
    assert [c.args[0].split("?")[0] for c in request.call_args_list] == [
        "http://thanos-query.cattle-monitoring-system.svc.cluster.local:9090/api/v1/query"
    ] * 3 + [
        "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100/loki/api/v1/query"
    ] * 2
    context.load_cert_chain.assert_called_once()


@pytest.mark.parametrize("which", ["exhausted", "tls", "loki", "dns"])
def test_does_not_fall_back_to_ip(reader: tuple[Mock, Mock], which: str) -> None:
    request, _ = reader
    errors: dict[str, list[object]] = {
        "exhausted": [refused() for _ in range(3)],
        "tls": [
            response(1),
            urllib.error.URLError(OSError("certificate verification failed")),
        ],
        "loki": [response(1), refused()],
        "dns": [urllib.error.URLError(OSError("no address"))],
    }
    request.side_effect = errors[which]
    with pytest.raises(urllib.error.URLError):
        CHECK["run"]("litellm-test")
    assert request.call_count == len(errors[which])


@pytest.mark.parametrize("body", [b"null", b"[]"])
def test_non_object_response_is_not_retried(reader: tuple[Mock, Mock], body: bytes) -> None:
    request, _ = reader
    request.side_effect = [io.BytesIO(body)]
    with pytest.raises(ValueError) as error:
        CHECK["run"]("litellm-test")
    assert str(error.value) == CHECK["QUERY_FAILURE"]
    request.assert_called_once()


def provisioning() -> dict[str, object]:
    return {
        "uid": "loki",
        "url": "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100",
        "jsonData": {
            "tlsSkipVerify": False,
            "tlsAuth": True,
            "tlsAuthWithCACert": True,
        },
        "secureJsonData": {
            "tlsCACert": "synthetic-ca",
            "tlsClientCert": "synthetic-cert",
            "tlsClientKey": "private-marker",
        },
    }


@pytest.mark.parametrize("bad", ["skip", "wrong-host", "duplicate", "malformed"])
def test_reject_unsafe_sidecar_source(bad: str, reader: tuple[Mock, Mock]) -> None:
    source = provisioning()
    if bad == "skip":
        cast("dict[str, object]", source["jsonData"])["tlsSkipVerify"] = True
    if bad == "wrong-host":
        source["url"] = "https://unrelated.example"
    text = json.dumps({"datasources": [source] * (2 if bad == "duplicate" else 1)})
    if bad == "malformed":
        text = "[private-marker"
    with (
        patch.object(Path, "read_text", return_value=text),
        pytest.raises(ValueError, match="Cannot verify provisioned") as err,
    ):
        CHECK["run"]("litellm-test", grafana_sidecar=True)
    assert err.value.__suppress_context__
    assert "private-marker" not in str(err.value)
    reader[0].assert_not_called()


def test_sidecar_no_retry_and_no_credential_files_left(reader: tuple[Mock, Mock]) -> None:
    request, context = reader
    request.side_effect = [refused()]
    text = json.dumps({"datasources": [provisioning()]})
    with (
        patch.object(Path, "read_text", return_value=text),
        patch("os.memfd_create", create=True, side_effect=[81, 82]),
        patch("os.fdopen"),
        patch("os.close") as close,
        pytest.raises(urllib.error.URLError),
    ):
        CHECK["run"]("vllm-test", "vllm", grafana_sidecar=True)
    context.load_cert_chain.assert_called_once_with("/proc/self/fd/81", "/proc/self/fd/82")
    assert [c.args for c in close.call_args_list] == [(82,), (81,)]
    assert request.call_count == 1
