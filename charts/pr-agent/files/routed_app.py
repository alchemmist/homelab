"""Assign a stable model order to each GitHub pull request."""

from hashlib import sha256
from typing import Any

from pr_agent.servers import github_app

app = github_app.app
_original = github_app.handle_request


async def routed_request(body: dict[str, Any], event: str, delivery_id: str | None = None):
    """Change only the settings copy created for this signed webhook."""
    pr = body.get("pull_request") or body.get("issue") or {}
    repo = (body.get("repository") or {}).get("full_name")
    number = pr.get("number")
    if repo and number and (body.get("pull_request") or pr.get("pull_request")):
        key = f"{repo.lower()}#{number}".encode()
        if sha256(key).digest()[0] & 1:
            settings = github_app.context["settings"]
            primary = settings.config.model
            retries = settings.config.fallback_models
            if retries:
                settings.set("CONFIG.MODEL", retries[0])
                settings.set("CONFIG.FALLBACK_MODELS", [primary] * len(retries))
    return await _original(body, event, delivery_id)


github_app.handle_request = routed_request
