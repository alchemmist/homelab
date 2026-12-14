One-shot operator check, not an Argo Application. Verify the private controller
Service owns 10.43.141.219 and has one Ready endpoint on socrat-4. Create the
rendered policy and ConfigMap before the Job; use create, not apply/adoption.
Read the verdict and remove the Job and its Pods before removing the policy
and script. No DNS, Kubernetes credentials, public address or registry API
calls from the probe. A private off verdict does not prove public termination.

Before creating anything, run `python3 scripts/moscow_wire_peer.py` from the
reviewed repository root. This operator-side check also covers the shared
`check.py` used by `moscow-wire-active`, `moscow-vpn-tls-check` and
`moscow-solver-wire/client`. It reads only the Service, its EndpointSlice
listing and the referenced Pod via context `Socrat`. Stop on a mismatch or
unavailable read. Do not copy a new IP blindly or open DNS egress. A match
is a point-in-time mapping check, not a lock, an HTTP/TLS result, approval
to launch a Job or verification of a previously rendered ConfigMap.
