"""Anonymous fixed-entrance Syncthing admission. Never follow or print the OIDC Location."""

import re
import subprocess
from urllib.parse import parse_qs, urlsplit

import yaml

from ci.quality.public_web_catalog import CATALOG

HOST = "sync.socrat.alchemmist.xyz"
GUI_PATHS = ("/", "/sync/")
REST_PATHS = ("/rest/system/config", "/sync/rest/system/config")


def valid_login(location: str) -> bool:
    """Require the real issuer, dedicated client/callback and PKCE without logging state."""
    url = urlsplit(location)
    query = parse_qs(url.query, keep_blank_values=True)
    return (
        (url.scheme, url.netloc, url.path, url.fragment)
        == ("https", "auth.socrat.alchemmist.xyz", "/application/o/authorize/", "")
        and all(
            query.get(k) == [v]
            for k, v in {
                "client_id": "socrat-syncthing",
                "response_type": "code",
                "redirect_uri": f"https://{HOST}/oauth2/callback",
                "code_challenge_method": "S256",
            }.items()
        )
        and query.get("scope") == ["openid profile groups"]
        and len(query.get("state", [])) == 1
        and bool(query["state"][0])
        and len(query.get("code_challenge", [])) == 1
        and bool(re.fullmatch(r"[A-Za-z0-9_-]{43}", query["code_challenge"][0]))
    )


def main() -> int:
    """Use system trust, no retries, no cookies and the catalog timeout."""
    passed = True
    for site, row in yaml.safe_load(CATALOG.read_text())["replicas"].items():
        for path in (*GUI_PATHS, *REST_PATHS):
            result = subprocess.run(
                [
                    "curl",
                    "-q",
                    "--silent",
                    "--noproxy",
                    "*",
                    "--proto",
                    "=https",
                    "--resolve",
                    f"{HOST}:443:{row['publicIP']}",
                    "--connect-timeout",
                    "4",
                    "--max-time",
                    "7",
                    "--max-filesize",
                    "65536",
                    "-o",
                    "/dev/null",
                    "-w",
                    "%{http_code}\\n%header{location}",
                    f"https://{HOST}{path}",
                ],
                capture_output=True,
                check=False,
            )
            status, _, location = result.stdout.partition(b"\n")
            try:
                ok = not result.returncode and (
                    status == b"302" and valid_login(location.decode("ascii"))
                    if path in GUI_PATHS
                    else status == b"401" and not location
                )
            except ValueError:
                ok = False
            print(site, path, "matched" if ok else "failed", flush=True)
            passed &= ok
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
