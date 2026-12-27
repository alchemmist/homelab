"""Observer CronJob diagnostics only. No auth/cache policy, retries or secrets logged."""

import contextlib
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
from collections.abc import Iterator
from typing import Protocol, cast

HTTP_STATUS_MIN = 100
HTTP_STATUS_MAX = 599
STAGE_LABELS = {
    "/api/v3/core/groups/": "idp_groups",
    "/api/v3/core/users/": "idp_users",
    "/apis/management.cattle.io/v3/users": "native_users",
    "/apis/management.cattle.io/v3/userattributes": "native_attributes",
    "/apis/management.cattle.io/v3/authconfigs/genericoidc": "native_authconfig",
}
NATIVE_USERATTRIBUTES_PATCH_PREFIX = "/apis/management.cattle.io/v3/userattributes/"


class ObservedRequest(Protocol):
    """The request surfaces the fixed stage labels read."""

    full_url: str

    def get_method(self) -> str:
        """Return the fixed HTTP verb of the observed request."""
        ...


class ObservedResponse(Protocol):
    """The response surface the wrapper closes after the read."""

    def close(self) -> None:
        """Release the finished response."""
        ...


class InnerOpener(Protocol):
    """The opener surface the observer wrapper delegates to."""

    def open(self, fullurl: object, *args: object, **kwargs: object) -> ObservedResponse:
        """Run one URL open, mirroring the urllib opener contract."""
        ...


class OpenerProvider(Protocol):
    """The callable surface the controller stores as its opener."""

    def __call__(self, *args: object, **kwargs: object) -> object:
        """Build one inner opener for a reconciliation call."""
        ...


class ObservedController(Protocol):
    """The reconciliation controller surface the runner observes."""

    opener: OpenerProvider

    def reconcile_rancher(self) -> object:
        """Run one reconciliation pass through the opener."""
        ...


class DiagnosticError(RuntimeError):
    """Runtime error raised when an observer diagnostic fails."""

    event: dict[str, object]

    def __init__(self, event: dict[str, object]) -> None:
        """Keep only the bounded diagnostic metadata for later extraction."""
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


def local_failure_kind(error: BaseException) -> dict[str, object]:
    """Map the local decode and I/O failure kinds without exception text."""
    if isinstance(error, json.JSONDecodeError):
        return {"kind": "invalid_json"}
    if isinstance(error, OSError):
        return {"kind": "io_error"}
    return {"kind": "validation_or_internal"}


def classify(error: BaseException) -> dict[str, object]:
    """Never use exception strings, URL, headers, body, subject or request data."""
    if isinstance(error, urllib.error.HTTPError):
        status = error.code if HTTP_STATUS_MIN <= error.code <= HTTP_STATUS_MAX else 0
        return {"kind": "http_status", "http_status": status}
    if isinstance(error, urllib.error.URLError):
        if isinstance(error.reason, BaseException):
            return classify(error.reason)
        return {"kind": "transport_error"}
    mapped = classify_network(error)
    if mapped is not None:
        return mapped
    return local_failure_kind(error)


def stage(request: ObservedRequest) -> str:
    """Map only fixed labels, never a logged URL or arbitrary path component."""
    path = urllib.parse.urlsplit(request.full_url).path
    labeled = STAGE_LABELS.get(path)
    if labeled is not None:
        return labeled
    if path.startswith(NATIVE_USERATTRIBUTES_PATCH_PREFIX) and request.get_method() == "PATCH":
        return "native_cache_patch"
    return "dependency_other"


class ObservedHTTP:
    """urllib opener wrapper that records request diagnostics."""

    def __init__(self, inner: InnerOpener) -> None:
        """Remember the inner opener that performs the real transport open."""
        self.inner = inner

    @contextlib.contextmanager
    def open(self, request: ObservedRequest, *args: object, **kwargs: object) -> Iterator[object]:
        """Open a URL while recording timing and phase metrics."""
        started = time.monotonic()
        phase = "https_open"
        response: ObservedResponse | None = None
        try:
            response = self.inner.open(request, *args, **kwargs)
            phase = "response_read"
            yield response
        except Exception as error:
            event = {
                "event": "observer_reconciliation_failed",
                "stage": stage(request),
                "phase": phase,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "mutation_may_have_applied": request.get_method() == "PATCH",
                **classify(error),
            }
            raise DiagnosticError(event) from None
        finally:
            if response is not None:
                response.close()


def failure_event(error: BaseException) -> dict[str, object]:
    """Extract the bounded diagnostic metadata; never render context chain text."""
    current: BaseException | None = error
    seen: set[int] = set()
    for _ in range(12):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        if isinstance(current, DiagnosticError):
            return dict(current.event)
        current = current.__cause__ or current.__context__
    return {
        "event": "observer_reconciliation_failed",
        "stage": "snapshot_or_plan",
        "phase": "validation",
        "mutation_may_have_applied": None,
        **classify(error),
    }


def run(controller: ObservedController) -> int:
    """Observe exactly one reconciliation and report the bounded outcome."""
    original = controller.opener

    def observed(*args: object, **kwargs: object) -> ObservedHTTP:
        return ObservedHTTP(cast("InnerOpener", original(*args, **kwargs)))

    controller.opener = observed
    started = time.monotonic()
    try:
        controller.reconcile_rancher()
    except Exception as error:
        print(json.dumps(failure_event(error), sort_keys=True), flush=True)
        raise SystemExit(1) from None
    finally:
        controller.opener = original
    print(
        json.dumps(
            {
                "event": "observer_reconciliation_completed",
                "duration_ms": round((time.monotonic() - started) * 1000),
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    import observer_membership

    raise SystemExit(run(cast("ObservedController", observer_membership)))
