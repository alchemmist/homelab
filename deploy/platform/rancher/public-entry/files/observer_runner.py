"""Observer CronJob diagnostics only. No auth/cache policy, retries or secrets logged."""

import contextlib
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from typing import Protocol, cast

MIN_HTTP_STATUS = 100
MAX_HTTP_STATUS = 599
CAUSE_WALK_LIMIT = 12
NATIVE_API_PREFIX = "/apis/management.cattle.io/v3/"
HTTPS_OPEN_PHASE = "https_open"
RESPONSE_READ_PHASE = "response_read"
FAILURE_EVENT = "observer_reconciliation_failed"
COMPLETED_EVENT = "observer_reconciliation_completed"


class Response(Protocol):
    """Minimal response surface the observer relies on."""

    def read(self) -> bytes:
        """Return the response body."""
        ...

    def close(self) -> None:
        """Release the response resources."""
        ...


class Opener(Protocol):
    """Minimal opener surface the observer wrapper needs."""

    def open(self, request: urllib.request.Request, *args: object, **kwargs: object) -> Response:
        """Open the URL and return the wrapped response."""
        ...


class DiagnosticError(RuntimeError):
    """Runtime error raised when an observer diagnostic fails."""

    def __init__(self, event: dict[str, object]) -> None:
        """Initialize the diagnostic failure with its bounded event."""
        super().__init__("Observer dependency operation failed")
        self.event = event


def classify_network(error: BaseException) -> dict[str, object] | None:
    """Never use exception strings, URL, headers, body, subject or request data."""
    if isinstance(error, ssl.SSLCertVerificationError):
        return {"kind": "tls_certificate"}
    if isinstance(error, ssl.SSLError):
        return {"kind": "tls_error"}
    if isinstance(error, (socket.gaierror, TimeoutError)):
        return {"kind": "dns_error" if isinstance(error, socket.gaierror) else "timeout"}
    if isinstance(error, ConnectionRefusedError):
        return {"kind": "connection_refused"}
    if isinstance(error, ConnectionError):
        return {"kind": "connection_error"}
    return None


def classify(error: BaseException) -> dict[str, object]:
    """Never use exception strings, URL, headers, body, subject or request data."""
    if isinstance(error, urllib.error.HTTPError):
        status = error.code if MIN_HTTP_STATUS <= error.code <= MAX_HTTP_STATUS else 0
        return {"kind": "http_status", "http_status": status}
    if isinstance(error, urllib.error.URLError):
        return (
            classify(error.reason)
            if isinstance(error.reason, BaseException)
            else {"kind": "transport_error"}
        )
    mapped = classify_network(error)
    if mapped is not None:
        return mapped
    if isinstance(error, json.JSONDecodeError):
        return {"kind": "invalid_json"}
    if isinstance(error, OSError):
        return {"kind": "io_error"}
    return {"kind": "validation_or_internal"}


def stage(request: urllib.request.Request) -> str:
    """Map a request to a fixed dependency stage name from a closed allowlist."""
    path = urllib.parse.urlsplit(request.full_url).path
    exact = {
        "/api/v3/core/groups/": "idp_groups",
        "/api/v3/core/users/": "idp_users",
        NATIVE_API_PREFIX + "users": "native_users",
        NATIVE_API_PREFIX + "userattributes": "native_attributes",
        NATIVE_API_PREFIX + "authconfigs/genericoidc": "native_authconfig",
    }
    if path in exact:
        return exact[path]
    if path.startswith(NATIVE_API_PREFIX + "userattributes/") and request.get_method() == "PATCH":
        return "native_cache_patch"
    return "dependency_other"


class ObservedHTTP:
    """urllib opener wrapper that records request diagnostics."""

    def __init__(self, inner: Opener) -> None:
        """Wrap the inner opener without inspecting it."""
        self.inner = inner

    @contextlib.contextmanager
    def open(
        self,
        request: urllib.request.Request,
        *args: object,
        **kwargs: object,
    ) -> Iterator[Response]:
        """Open a URL while recording timing and phase metrics."""
        started = time.monotonic()
        phase = HTTPS_OPEN_PHASE
        response: Response | None = None
        try:
            response = self.inner.open(request, *args, **kwargs)
            phase = RESPONSE_READ_PHASE
            yield response
        except Exception as error:
            event = {
                "event": FAILURE_EVENT,
                "stage": stage(request),
                "phase": phase,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "mutation_may_have_applied": request.get_method() == "PATCH",
                **classify(error),
            }
            raise DiagnosticError(event) from error
        finally:
            if response is not None:
                response.close()


def failure_event(error: BaseException) -> dict[str, object]:
    """Extract the first bounded observer event from the exception chain."""
    # Existing controller deliberately suppresses exception text, but retains
    # context. Find only our bounded metadata; never render underlying context.
    current: BaseException | None = error
    seen: set[int] = set()
    for _ in range(CAUSE_WALK_LIMIT):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        if isinstance(current, DiagnosticError):
            return dict(current.event)
        current = current.__cause__ or current.__context__
    return {
        "event": FAILURE_EVENT,
        "stage": "snapshot_or_plan",
        "phase": "validation",
        "mutation_may_have_applied": None,
        **classify(error),
    }


class Controller(Protocol):
    """Reconciliation surface the runner depends on."""

    opener: Callable[[ssl.SSLContext | None], object]

    def reconcile_rancher(self) -> object:
        """Reconcile the rancher state; return value is opaque to the runner."""
        ...


def run(controller: Controller) -> int:
    """Install the observed opener, run once, and print one bounded event."""
    original = controller.opener

    def observed(context: ssl.SSLContext | None = None) -> ObservedHTTP:
        return ObservedHTTP(cast("Opener", original(context)))

    controller.opener = observed
    started = time.monotonic()
    try:
        controller.reconcile_rancher()
    except Exception as error:
        print(json.dumps(failure_event(error), sort_keys=True), flush=True)
        raise SystemExit(1) from error
    finally:
        controller.opener = original
    print(
        json.dumps(
            {
                "event": COMPLETED_EVENT,
                "duration_ms": round((time.monotonic() - started) * 1000),
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    import observer_membership

    raise SystemExit(run(cast("Controller", observer_membership)))
