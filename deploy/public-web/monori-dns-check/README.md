Run the read-only discovery/JWKS check inside a disposable tokenless Pod on
the backend node, using normal ClusterFirst DNS and **no hostAliases**. No
IP override, CA change, HTTP redirect, login or token request. A negative
result blocks removal from a running backend until the platform path works;
it does not justify adding a hosts entry elsewhere. Verify again from the
actual backend after migration. Keep the existing observer revocation/freshness
checks healthy when changing the shared CoreDNS rule.
