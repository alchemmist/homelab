import ssl

class SSLOptions:
    def __init__(self, context: ssl.SSLContext, server_hostname: str) -> None: ...

class URLParameters:
    ssl_options: SSLOptions
    stack_timeout: float
    socket_timeout: float
    blocked_connection_timeout: float
    def __init__(self, url: str) -> None: ...

class BasicProperties:
    def __init__(self, *, delivery_mode: int) -> None: ...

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

class BlockingConnection:
    is_open: bool
    def __init__(self, parameters: URLParameters) -> None: ...
    def channel(self) -> _Channel: ...
    def close(self) -> None: ...
