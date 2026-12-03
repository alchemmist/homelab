One-shot namespace only. The frontend and mock issuer use distinct disposable
keys. Upstream is fixed to TLS on loopback; the Pod has no egress. Only the
Monori backend may reach the frontend. Send only the public hardcoded fixture
values in backend.py, never read process credentials. Expect the fixture's
specific invalid-grant response, never a successful token exchange. With a
mismatched upstream trust root expect gateway failure instead. Remove the
entire namespace. Not a real issuer, login, PKCE verifier or production route.
