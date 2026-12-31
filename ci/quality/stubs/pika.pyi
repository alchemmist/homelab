import ssl
from collections.abc import Callable, Sequence

class SSLOptions:
    def __init__(self, context: ssl.SSLContext, server_hostname: str) -> None: ...

class URLParameters:
    ssl_options: SSLOptions
    stack_timeout: float
    socket_timeout: float
    blocked_connection_timeout: float
    def __init__(self, url: str) -> None: ...

class BasicProperties:
    delivery_mode: int | None
    message_id: str | None
    correlation_id: str | None
    reply_to: str | None
    content_type: str | None
    def __init__(
        self,
        *,
        delivery_mode: int,
        content_type: str | None = ...,
        message_id: str | None = ...,
        correlation_id: str | None = ...,
    ) -> None: ...

class _GetOk:
    delivery_tag: int

class _Channel:
    def confirm_delivery(self) -> None: ...
    def basic_publish(
        self,
        exchange: str,
        routing_key: str,
        body: bytes,
        properties: BasicProperties,
        *,
        mandatory: bool,
    ) -> None: ...
    def basic_get(
        self, queue: str, *, auto_ack: bool
    ) -> tuple[_GetOk | None, BasicProperties | None, bytes | None]: ...
    def basic_reject(self, delivery_tag: int, *, requeue: bool) -> None: ...
    def basic_ack(self, delivery_tag: int) -> None: ...

class _Loop:
    def call_later(self, delay: float, callback: Callable[[], None]) -> object: ...

class SelectConnection:
    is_closed: bool
    def _terminate_stream(self, error: Exception) -> None: ...
    @classmethod
    def create_connection(
        cls,
        connection_configs: Sequence[ConnectionParameters],
        on_done: Callable[[object], None],
        custom_ioloop: _Loop | None = ...,
        workflow: object = ...,
    ) -> object: ...

class BlockingConnection:
    is_open: bool
    def __init__(
        self,
        parameters: URLParameters | ConnectionParameters,
        _impl_class: type[SelectConnection] | None = ...,
    ) -> None: ...
    def channel(self) -> _Channel: ...
    def close(self) -> None: ...

class PlainCredentials:
    def __init__(self, username: str, password: str) -> None: ...

class ConnectionParameters:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        virtual_host: str,
        credentials: PlainCredentials,
        ssl_options: SSLOptions,
        socket_timeout: float,
        stack_timeout: float,
        blocked_connection_timeout: float,
        heartbeat: int,
    ) -> None: ...

class _Exceptions:
    class AMQPError(Exception): ...

exceptions: _Exceptions
