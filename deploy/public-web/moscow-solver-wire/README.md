Operator-only TCP/80 path check on the private Moscow controller. Not an ACME
Challenge or a publisher. The solver binary matches the live controller's
configured v1.21.3 tag by digest; it receives only hardcoded non-ACME fixture
values. No Ingress, issuer, Certificate, public listener, watch or RBAC change.
Create policy first, then Pod and Service, then the private CRD once Ready.
Use the client overlay only through the verified private controller Service.
Remove the CRD first and then remove all temporary objects; removing YAML alone
is not cleanup. Do not copy fixture credentials or paths into a real Challenge.

Observed boundary, 2026-12-02: while the Job verified the exact fixture response
on the private controller, a workstation requested the identical HTTP Host and
challenge path using each fixed public IPv4 without following redirects. HOME
returned 404, Moscow returned 301 to the same hostname and path on HTTPS, and
NL timed out. The same solver Pod UID on socrat-4 was Ready on both sides of
the external samples. Do not treat this as DNS propagation, a real Challenge,
a CA rejection or evidence about the destination of the redirect. In particular,
publishing an A record alone cannot make this sampled HTTP listener return the
local solver bytes. Verify the public response with a live presentation before
proceeding to issuance. Never park the multi-port relay just to test port 80.
