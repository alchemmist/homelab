# Typed surface of the authentik 2026.8.6 proxy provider model: the
# dedicated rustfs browser provider is created and rolled back via it.

from typing import ClassVar

from authentik._managers import _Manager

class ProxyProvider:
    objects: ClassVar[_Manager[ProxyProvider]]
    pk: object
    name: object
    mode: object
    external_host: object
    internal_host: object
    cookie_domain: object
    skip_path_regex: object
    intercept_header_auth: object
    basic_auth_enabled: object
    authentication_flow_id: object
    authorization_flow_id: object
    invalidation_flow_id: object
    property_mappings: _Manager[object]
    redirect_uris: object
    certificate_id: object
    client_id: object
    client_secret: str
    signing_key_id: object
    encryption_key_id: object
    backchannel_application: _Manager[object]
    def set_oauth_defaults(self) -> None: ...
    def save(self) -> None: ...
    def delete(self) -> None: ...
