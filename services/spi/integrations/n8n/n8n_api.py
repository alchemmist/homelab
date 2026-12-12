"""Explicit operator transport to the existing native localhost n8n API.

Run on its host or establish an authorized private SSH tunnel yourself.
No automatic activation, credential creation, retries or public auth fallback.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import override

BASE = Path(__file__).resolve().parents[2]
CONFIG = Path.home() / ".config/n8n"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """RedirectHandler that refuses every hop; the localhost VIP must answer."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        return None


def api(method: str, path: str, body: object = None) -> dict[str, object]:
    """Call one reviewed localhost n8n API path with the operator API key.

    Only relative reviewed paths reach the transport, and responses beyond
    the reviewed bound fail closed; no retries or auth fallback ever run.
    """
    if path.startswith("/") or "://" in path or ".." in path:
        msg = "INVALID_N8N_API_PATH"
        raise ValueError(msg)
    request = urllib.request.Request(
        "http://127.0.0.1:5678/api/v1/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "X-N8N-API-KEY": (CONFIG / "api-key").read_text().strip(),
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=30) as response:
        raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            msg = "N8N_RESPONSE_TOO_LARGE"
            raise ValueError(msg)
        result: object = json.loads(raw) if raw else {}
    return result if isinstance(result, dict) else {}
