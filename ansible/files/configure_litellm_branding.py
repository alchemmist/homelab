"""Configure LiteLLM branding (logo/favicon URLs) via its admin API."""

import argparse
import base64
import json
import subprocess
import urllib.request
from typing import cast

from controller_service import LITELLM_HOST, check_litellm_route, litellm_transport

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--check-route",
    action="store_true",
    help="Check only DNS and anonymous rejection; do not read credentials or change state",
)
args = parser.parse_args()


def kubectl(*args: str) -> str:
    """Run kubectl in the llm namespace and return stdout."""
    return subprocess.check_output(["kubectl", "-n", "llm", *args], text=True)


base, opener = litellm_transport(["kubectl"])
if args.check_route:
    check_litellm_route(base, opener)
    print("LiteLLM Service DNS verified; anonymous models request rejected with 401")
    raise SystemExit(0)

secret = json.loads(kubectl("get", "secret", "litellm-env", "-o", "json"))
key = base64.b64decode(secret["data"]["LITELLM_MASTER_KEY"]).decode()
headers = {
    "Host": LITELLM_HOST,
    "Authorization": "Bearer " + key,
    "Content-Type": "application/json",
}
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
    with opener.open(req, timeout=30) as response:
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
