# Private direct-socket rehearsal (not a public owner)

Create-only, temporary Moscow test; never reference this directory from an
Application. This Pod needs the existing production file-provider ConfigMap,
not its own hostname list or TLS keys. Uses the pinned running controller
image, no API credentials or capabilities. Unlike the public CNI candidate,
the listener is a real kernel socket on the **mesh** IP, not a hostPort DNAT.

1. Check the socket table, both NAT implementations, mesh SSH and workload
   health. Do not start if any fixture binding or same-named Pod exists.
2. Server-dry-run then create `pod.yaml`. Check exact mesh TCP 49580/49543 and
   loopback 49544; do not bind public IP, wildcard, or expose health/admin.
3. From HOME, dial 10.250.0.40:49543 with each managed SNI, validate TLS and
   revision fingerprint. Dial 49580 with the original Host and check the
   exact HTTPS redirect. For native checks use curl `--connect-to` with the
   original URL/SNI and untouched witness criteria. This is not a public test.
4. Delete this Pod, wait for absence and verify socket release. The active
   deadline is only a backstop, not cleanup. Do not change any live watchdog.
