# Moscow ingress marker

This application deploys the backend and the private HTTP route for the first
Moscow canary. It does not publish DNS, obtain a certificate, or bind a host
port. The existing private Moscow controller already watches the labeled CRDs
in `vpn-transit`; no namespace, RBAC, relay Deployment or controller change is
needed. Its private-probe ingress policy remains in effect. Only the Moscow
controller Pods may reach this marker over TCP/18081; the marker needs no token
or outbound connection. There is no Service of type LoadBalancer or NodePort.

After initial Git adoption the route is off: expect a private controller 404.
After separately approved private activation, use the controller, not the marker's
ClusterIP, for acceptance. Send `GET /ingress-check` with the fixed Host
`ingress-canary-moscow.alchemmist.xyz`: expect 200, the ASCII line
`moscow-ingress-canary-v1` with a trailing newline, and `Cache-Control: no-store`.
An unknown Host, trailing slash, POST, or absent HTTP-01 challenge must not
select this route. Confirm the Ready backend Pod UID and `socrat-4` placement.
A response on a public IP is not proof of this private routing path.

To withdraw the route with prune disabled, first commit a non-matching rule
(e.g. retain the exact Host/path and add its negation) and sync that change.
Verify the private response is now 404; then remove only this app's resources
through an explicitly reviewed targeted cleanup. Merely removing the Argo
Application or deleting its manifests from Git is not a verified rollback.
The marker is not the HTTP-01 solver; ACME issuance, public port ownership and
activation of the separate DNS canary each require their own approval.

## Git route switch (default: off)

The existing directory source now auto-detects Kustomize. `resources.yaml`
retains the original active rule; `kustomization.yaml` applies an inline route-off patch
by default. The resulting rule requires the fixed Host and its negation, so
no request can select it. The same IngressRoute identity remains managed:
Argo updates it in place even with `prune: false`. No resource deletion,
namespace change, controller change, DNS or certificate action is required.

For separately approved private activation, remove the complete `patches`
entry from kustomization.yaml (retain resources). To withdraw, restore that
entry and reconcile this child. Do not remove the child, resources entry,
route object, or directory to withdraw: prune is disabled. Verify the child
rendered and applied the contradictory match and then verify the private
request no longer reaches the marker (normally controller 404). Git state
alone is not evidence of reconciliation or immediate connection draining.
