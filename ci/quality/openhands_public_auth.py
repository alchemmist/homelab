"""Bounded anonymous OpenHands auth observations, never follow or emit OAuth material.

Constants and their rationale, which cannot live in per-name docstrings:

* :data:`Binding` holds the digests of the single-use ``state`` and
  ``code_challenge`` of one authorize URL; :data:`MAX_LOCATION_LENGTH` is the
  longest authorization redirect this probe will even parse.
* :data:`PRINTABLE_MIN`/:data:`PRINTABLE_MAX` make a control character
  ambiguous enough to split or log that the whole redirect is rejected when
  any appears: US through space, plus DEL.
* :data:`RESPONSE_PARTS` is three because the curl ``--write-out`` template
  appends the status line and Location, so a complete anonymous response
  always splits into exactly those parts.
* :data:`CURL` is resolved from PATH, like every other probe in this
  repository: the fixed argv contains no caller-supplied token, so PATH cannot
  be steered.
* :data:`MAX_QUERY_FIELDS` caps how many query parameters the authorize URL
  may carry before it is rejected.
* :data:`DENIAL_BODIES` lists the anonymous deny body with every
  trailing-newline spelling the peer sends; :data:`DENIED` marks a reviewed
  anonymous denial that carries no binding material.
"""

import hashlib
import ipaddress
import re
import subprocess
from typing import Final, Literal
from urllib.parse import parse_qsl, urlsplit

HOST = "openhands.socrat.alchemmist.xyz"
CALLBACK = "https://" + HOST + "/oauth2/callback"
Binding = tuple[bytes, bytes]
MAX_LOCATION_LENGTH = 4096
PRINTABLE_MIN = 33
PRINTABLE_MAX = 126
RESPONSE_PARTS = 3
CURL = "curl"
CURL_MAX_TIME_SECONDS = 7
CURL_CONNECT_TIMEOUT_SECONDS = 4
CURL_REQUEST_TIMEOUT_SECONDS = 9
CURL_MAX_RESPONSE_BYTES = 8192
MAX_QUERY_FIELDS = 10
DENIAL_BODIES = (b"Unauthorized", b"Unauthorized\n", b"Unauthorized\r\n")
DENIED: Final = True


def challenge(location: object) -> Binding:
    """Return the single-use binding digests of a reviewed authorize redirect.

    Rejects anything that is not exactly the expected authorization endpoint or
    that carries a control character, an unknown parameter, or a replayable
    ``state``/``code_challenge`` shape.
    """
    if (
        not isinstance(location, str)
        or len(location) > MAX_LOCATION_LENGTH
        or not location.isascii()
        or any(not PRINTABLE_MIN <= ord(c) <= PRINTABLE_MAX for c in location)
    ):
        msg = "invalid authorization redirect"
        raise ValueError(msg)
    url = urlsplit(location)
    if (url.scheme, url.netloc, url.path, url.fragment) != (
        "https",
        "auth.socrat.alchemmist.xyz",
        "/application/o/authorize/",
        "",
    ):
        msg = "unexpected authorization endpoint"
        raise ValueError(msg)
    pairs = parse_qsl(
        url.query, strict_parsing=True, keep_blank_values=True, max_num_fields=MAX_QUERY_FIELDS
    )
    q = dict(pairs)
    if (
        len(pairs) != len(q)
        or set(q)
        != {
            "approval_prompt",
            "client_id",
            "code_challenge",
            "code_challenge_method",
            "redirect_uri",
            "response_type",
            "scope",
            "state",
        }
        or q["redirect_uri"] != CALLBACK
        or q["response_type"] != "code"
        or q["code_challenge_method"] != "S256"
        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", q["code_challenge"])
        or not q["state"]
        or not q["client_id"]
        or sorted(q["scope"].split()) != ["groups", "offline_access", "openid", "profile"]
    ):
        msg = "unexpected authorization contract"
        raise ValueError(msg)
    digests = tuple(hashlib.sha256(q[key].encode()).digest() for key in ("state", "code_challenge"))
    return digests[0], digests[1]


CURL_FAILURES = {7: "connect-failed", 28: "request-timeout", 35: "tls-failed", 60: "untrusted"}


class TransportFailureError(Exception):
    """Credential-free classification, not the failed redirect or body.

    Only the fixed curl exit categories of :data:`CURL_FAILURES` may leave the
    probe in this exception; curl output is never included.
    """


def request(ip: str, path: str) -> Binding | Literal[True]:
    """Return the anonymous observation for ``path``.

    ``/`` yields the :data:`Binding` of the authorize redirect and ``/oauth2/auth``
    yields :data:`DENIED` for the reviewed anonymous denial; both raise on
    anything else, so callers branch on the probe path, never on the value's shape.
    """
    if path not in ("/", "/oauth2/auth"):
        msg = "unsupported auth probe"
        raise ValueError(msg)
    result = subprocess.run(
        [
            CURL,
            "--disable",
            "--noproxy",
            "*",
            "--proto",
            "=https",
            "--silent",
            "--max-filesize",
            str(CURL_MAX_RESPONSE_BYTES),
            "--connect-timeout",
            str(CURL_CONNECT_TIMEOUT_SECONDS),
            "--max-time",
            str(CURL_MAX_TIME_SECONDS),
            "--resolve",
            f"{HOST}:443:{ipaddress.IPv4Address(ip)}",
            "--write-out",
            "\\n%{response_code}\\n%header{location}",
            "https://" + HOST + path,
        ],
        capture_output=True,
        timeout=CURL_REQUEST_TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode:
        raise TransportFailureError(CURL_FAILURES.get(result.returncode, "transport-failed"))
    parts = result.stdout.rsplit(b"\n", RESPONSE_PARTS - 1)
    if len(parts) != RESPONSE_PARTS:
        msg = "incomplete response"
        raise ValueError(msg)
    body, status, location = parts
    if path == "/" and status == b"302":
        return challenge(location.decode("ascii"))
    if path == "/oauth2/auth" and status == b"401" and not location and body in DENIAL_BODIES:
        return DENIED
    msg = "unexpected anonymous response"
    raise ValueError(msg)


def check(ip: str) -> str:
    """Report whether two authorize redirects bind differently and the deny is anonymous.

    Both ``/`` probes are checked before :func:`request` can return
    :data:`DENIED`, so the narrowing of the bindings happens here rather than
    by trusting the caller's path.
    """
    stage = "request-started"
    try:
        stage = "first-redirect"
        first = request(ip, "/")
        stage = "second-redirect"
        second = request(ip, "/")
        stage = "anonymous-denial"
        denied = request(ip, "/oauth2/auth")
        if isinstance(first, tuple) and isinstance(second, tuple):
            if first[0] == second[0] or first[1] == second[1] or denied is not DENIED:
                return "unexpected-authorization-flow"
        else:
            return "unexpected-authorization-flow"
    except TransportFailureError as exc:
        return f"{stage}-{exc}"
    except subprocess.TimeoutExpired:
        return f"{stage}-process-timeout"
    except (OSError, subprocess.SubprocessError, ValueError):
        return f"{stage}-unverified"
    return "matched"
