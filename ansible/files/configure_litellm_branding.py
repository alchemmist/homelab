"""Configure LiteLLM branding (logo/favicon URLs) via its admin API."""

import base64
import json
import subprocess
import urllib.request
from typing import cast


def kubectl(*args: str) -> str:
    """Run kubectl in the llm namespace and return stdout."""
    return subprocess.check_output(["kubectl", "-n", "llm", *args], text=True)


secret = json.loads(kubectl("get", "secret", "litellm-env", "-o", "json"))
key = base64.b64decode(secret["data"]["LITELLM_MASTER_KEY"]).decode()
address = kubectl("get", "svc", "litellm", "-o", "jsonpath={.spec.clusterIP}")
base = "http://" + address + ":4000"
headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
urls = {
    "logo_url": "https://llm.alchemmist.xyz/branding/socrat-logo-light-v1.svg",
    "logo_url_dark": "https://llm.alchemmist.xyz/branding/socrat-logo-dark-v1.svg",
    "favicon_url": "https://llm.alchemmist.xyz/branding/socrat-icon-v1.png",
}


def request(
    path: str,
    payload: object | None = None,
    method: str | None = None,
) -> dict[str, object]:
    """Call the LiteLLM admin API and return the decoded JSON object."""
    req = urllib.request.Request(
        base + path,
        headers=headers,
        method=method or ("GET" if payload is None else "PATCH"),
        data=None if payload is None else json.dumps(payload).encode(),
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        return cast("dict[str, object]", json.load(response))


for url in set(urls.values()):
    with urllib.request.urlopen(url, timeout=30) as response:
        if response.headers.get_content_type() != (
            "image/svg+xml" if url.endswith(".svg") else "image/png"
        ):
            message = "Brand asset returned an unexpected content type"
            raise RuntimeError(message)
current = cast("dict[str, dict[str, object]]", request("/get/ui_theme_settings"))["values"]
if any(current.get(name) != url for name, url in urls.items()):
    request("/config/update", {"general_settings": {"store_model_in_db": True}}, method="POST")
    request("/update/ui_theme_settings", {**current, **urls})
    print("updated branding")
else:
    print("branding unchanged")
actual = cast("dict[str, dict[str, object]]", request("/get/ui_theme_settings"))["values"]
if any(actual.get(name) != url for name, url in urls.items()):
    message = "Branding readback failed"
    raise RuntimeError(message)
print("branding verified")
