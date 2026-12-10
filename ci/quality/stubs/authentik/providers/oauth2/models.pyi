# Typed surface of the authentik 2026.8.6 oauth2 provider models: the
# native rustfs provider and its policy scope mapping are pinned by name.

from typing import ClassVar

from authentik._managers import _Manager

class OAuth2Provider:
    objects: ClassVar[_Manager[OAuth2Provider]]
    pk: object
    name: object
    property_mappings: _Manager[object]
    redirect_uris: object
    certificate_id: object
    client_id: object
    client_secret: str
    signing_key_id: object
    encryption_key_id: object

class ScopeMapping:
    objects: ClassVar[_Manager[ScopeMapping]]
    expression: str
