# Combined direct-socket rehearsal

`python3 build.py` renders a **create-only** ConfigMap and time-limited Pod on
socrat-4. Do not reference this directory from an Application. Follow the
release/cleanup instructions in `../moscow-direct-socket-check/README.md` for
all eight mesh bindings and the extra loopback entrypoint. Server-dry-run the
List before creating it. Unlike the public owner there is no low port, public
IP, API token, certificate Secret or bind capability. The original managed
front file supplies web/HTTP-01/VPN-SNI rules, while dedicated data ports forward
only to the existing VPN transit Service. Remove the Pod before the ConfigMap.
Binding eight ports is not the same as checking eight application protocols.
