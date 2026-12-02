Operator-only TCP/80 path check on the private Moscow controller. Not an ACME
Challenge or a publisher. The solver binary matches the live controller's
configured v1.21.3 tag by digest; it receives only hardcoded non-ACME fixture
values. No Ingress, issuer, Certificate, public listener, watch or RBAC change.
Create policy first, then Pod and Service, then the private CRD once Ready.
Use the client overlay only through the verified private controller Service.
Remove the CRD first and then remove all temporary objects; removing YAML alone
is not cleanup. Do not copy fixture credentials or paths into a real Challenge.
