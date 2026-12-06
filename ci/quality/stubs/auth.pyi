# Typed surface of the patched upstream wiki auth module baked into the
# runtime image: the OIDC mount imports it from the app working directory.

class _PasswordHasher:
    @staticmethod
    def hash(value: str) -> str: ...

PASSWORD_HASHER: _PasswordHasher
