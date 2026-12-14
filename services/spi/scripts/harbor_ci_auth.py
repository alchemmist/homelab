"""Authenticate the existing push robot over verified HTTPS; never log credentials.

BuildKit receives the ordinary Docker credential file, not an alternate token or
public registry. Its isolated Go TLS setting is configured by the workflow. The CLI
failure path never exposes URLs, HTTP bodies, credential material or token text.
"""

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import cast, override

HOST = "harbor.socrat.alchemmist.xyz"
MAX_TOKEN_RESPONSE_BYTES = 65536


def configure(repository: str) -> None:
    """Authenticate the push robot and write the ordinary Docker credential file.

    Normal DNS, native robot auth and certificate verification are
    used, and no redirects are expected or followed on the native
    registry machine endpoint. The claim check is only a grant sanity
    check of an HTTPS-authenticated issuer response; registry
    signature validation remains the registry's responsibility.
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
        {"service": "harbor-registry", "scope": "repository:" + repository + ":pull,push"}
    )
    request = urllib.request.Request(
        "https://" + HOST + "/service/token?" + query, headers={"Authorization": "Basic " + auth}
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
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

    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
        body = response.read(MAX_TOKEN_RESPONSE_BYTES + 1)
        if len(body) > MAX_TOKEN_RESPONSE_BYTES:
            msg = "TOKEN_RESPONSE_TOO_LARGE"
            raise ValueError(msg)
        result = cast("dict[str, object]", json.loads(body))
    token = result.get("token") or result.get("access_token")
    if not isinstance(token, str):
        msg = "TOKEN_RESPONSE_INVALID"
        raise ValueError(msg)
    part = token.split(".")[1]
    claims = cast(
        "dict[str, object]",
        json.loads(base64.urlsafe_b64decode(part + "=" * ((-len(part)) % 4))),
    )
    grants = [
        x
        for x in cast("list[dict[str, object]]", claims.get("access", []))
        if x.get("type") == "repository" and x.get("name") == repository
    ]
    if not any({"pull", "push"} <= set(cast("list[str]", x.get("actions", []))) for x in grants):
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
    sys.stdout.write(
        "Verified scoped robot pull/push grant; configured private ephemeral Docker credentials.\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    try:
        configure(args.repository)
    except Exception as error:
        sys.stderr.write("Harbor authentication preflight failed: " + type(error).__name__ + "\n")
        raise SystemExit(1) from None
