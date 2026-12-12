"""Authenticate the existing push robot over verified HTTPS; never log credentials.

BuildKit receives the ordinary Docker credential file, not an alternate token or
public registry. Its isolated Go TLS setting is configured by the workflow.
The __main__ failure path prints only the exception type name: no URLs, HTTP
bodies, credential material or token text ever appear in tracebacks.
"""

import argparse
import base64
import http.client
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import override
from urllib.request import Request

HOST = "harbor.socrat.alchemmist.xyz"
MAX_TOKEN_BYTES = 65536


def configure(repository: str) -> None:
    """Verify the scoped robot push grant and write a private Docker config.

    The exchange uses normal DNS, native robot auth and certificate
    verification; no redirects are involved in the native registry
    machine endpoint. The parsed grant is only a sanity check of an
    HTTPS-authenticated issuer response — registry signature
    validation remains the registry's responsibility.
    """
    if not re.fullmatch(r"homelab/[a-z0-9-]+", repository):
        msg = "INVALID_REPOSITORY"
        raise ValueError(msg)
    username, password = os.environ["HARBOR_USERNAME"], os.environ["HARBOR_PASSWORD"]
    if not username or not password or "\n" in username or "\n" in password:
        msg = "INVALID_CREDENTIAL_CONFIGURATION"
        raise ValueError(msg)
    auth = base64.b64encode((username + ":" + password).encode()).decode()
    query = urllib.parse.urlencode(
        {
            "service": "harbor-registry",
            "scope": "repository:" + repository + ":pull,push",
        }
    )
    request = urllib.request.Request(
        "https://" + HOST + "/service/token?" + query,
        headers={"Authorization": "Basic " + auth},
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        @override
        def redirect_request(self, *_args: object, **_kwargs: object) -> Request | None:
            """Refuse redirects so the token exchange never follows them."""
            return None

    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
        body = response.read(MAX_TOKEN_BYTES + 1)
        if len(body) > MAX_TOKEN_BYTES:
            msg = "TOKEN_RESPONSE_TOO_LARGE"
            raise ValueError(msg)
        result = json.loads(body)
    token = result.get("token") or result.get("access_token")
    if not isinstance(token, str):
        msg = "TOKEN_RESPONSE_INVALID"
        raise TypeError(msg)
    part = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(part + "=" * ((-len(part)) % 4)))
    grants = [
        x
        for x in claims.get("access", [])
        if x.get("type") == "repository" and x.get("name") == repository
    ]
    if not any({"pull", "push"} <= set(x.get("actions", [])) for x in grants):
        msg = "ROBOT_PUSH_GRANT_MISSING"
        raise ValueError(msg)
    directory = Path(tempfile.mkdtemp(prefix="harbor-ci-auth-", dir=os.environ["RUNNER_TEMP"]))
    directory.chmod(0o700)
    path = directory / "config.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump({"auths": {HOST: {"auth": auth}}}, stream)
    with Path(os.environ["GITHUB_ENV"]).open("a") as stream:
        stream.write("DOCKER_CONFIG=" + str(directory) + "\n")
    print(
        "Verified existing scoped robot pull/push grant; "
        "configured private ephemeral Docker credentials."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    try:
        configure(args.repository)
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        http.client.HTTPException,
    ) as error:
        print("Harbor authentication preflight failed: " + type(error).__name__)
        raise SystemExit(1) from None
