"""Exercise the real opener of each standalone DNS check without opening a socket."""

import io
import runpy
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable


class _Body(io.BytesIO):
    """A BytesIO body carrying the ``msg`` attribute urllib sets on responses."""

    msg: object = None


@pytest.mark.parametrize(
    "script",
    [
        "logging-coverage",
        "otel-log-delivery-matrix",
        "otel-application-http-smoke",
        "otel-application-trace-verify",
    ],
)
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_first_redirect_stops_native_client(
    script: str,
    status: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a valid-looking Location must not receive another request."""
    module = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / f"{script}.py"))
    seen: list[str] = []

    def respond(handler: urllib.request.HTTPSHandler, req: urllib.request.Request) -> object:
        seen.append(req.full_url)
        assert len(seen) == 1
        headers = Message()
        headers["Location"] = "https://other.invalid/new"
        return urllib.response.addinfourl(_Body(), headers, req.full_url, status)

    def exercise() -> None:
        """Drive one script's real client over the redirecting opener."""
        if script == "logging-coverage":
            cast("Callable[[object, object, str, int], object]", module["fetch"])(
                module["LOKI"], Mock(), '{host_name!=""}', 600
            )
        elif script == "otel-application-trace-verify":
            cast("Callable[[str], object]", module["fetch_trace"])("a" * 32)
        else:
            cast("Callable[[Path], object]", module["run"])(tmp_path / "report")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", respond)
    monkeypatch.setattr(module["ssl"], "create_default_context", Mock())
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("os.umask", lambda mask: None)
    with pytest.raises(urllib.error.HTTPError) as error:
        exercise()
    assert error.value.code == status
    assert len(seen) == 1
