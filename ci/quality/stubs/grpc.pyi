# Minimal typed surface of grpcio as exercised by the bounded Signal probe;
# the library itself ships no type information and is imported lazily.

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

class _RpcStatus:
    name: str

class RpcError(Exception):
    def code(self) -> _RpcStatus: ...

@runtime_checkable
class _StreamStub(Protocol):
    def __call__(
        self,
        request_iterator: Iterable[bytes],
        *,
        timeout: float,
        metadata: tuple[tuple[str, str], ...] = ...,
    ) -> Call: ...

class Channel:
    def stream_stream(self, method: str) -> _StreamStub: ...
    def close(self) -> None: ...

class Call:
    def initial_metadata(self) -> Iterable[tuple[str, str]]: ...
    def code(self) -> _RpcStatus: ...
    def cancel(self) -> None: ...

def secure_channel(
    target: str, credentials: object, options: Iterable[tuple[str, str]] | None = ...
) -> Channel: ...
def ssl_channel_credentials(
    root_certificates: bytes | None = ...,
    private_key: bytes | None = ...,
    certificate_chain: bytes | None = ...,
) -> object: ...
