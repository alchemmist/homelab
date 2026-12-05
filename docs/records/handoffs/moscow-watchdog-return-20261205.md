# Moscow incident return, 2026-12-05 UTC

The previous worker was deliberately fenced after four path failures. A late native
start missed initial local acceptance. The old controller treated the resulting
withdrawal as ambiguous. After independent owner verification a later authenticated
precommit probe failed while the coordinator held the Moscow claim. No socket
transfer had begun, but the exceptional exit left the durable hold. The original
port/probe failure and any connection to the home router outage remain unattributed.

Deployed release `48b0fb288` on socrat-2 and socrat-4 using their existing role
entrypoints, with the old release directories retained. No backend failover was
requested. The new relay phase is written only after verified withdrawal and
native startup; the earlier ambiguous phase still cannot self-promote. A failed
precommit witness returns to the same coordinator session for ABORT; uncertain
post-mutation failures remain fenced.

Before reconciling the exact incident hold, verified both controllers under their
host locks, the healthy backend, the eight native sockets and released Moscow CNI,
worker fence and external tunnel. Archived the specific Moscow claim under the
idle coordinator mutex; no general claim cleanup or expiry was introduced.
Invoked the new relay controller's coordinated failback once. The existing timer
was left enabled. The operation completed in 30.2 seconds. Acceptance receipt:
`1796465513871655101-cold-direct-return-accepted.json`. Six nodes Ready, nine of
nine non-terminating active Moscow pods Ready, native inactive, worker active,
verified direct socket owner, authenticated external tunnel passed, coordinator
clear, relay runtime gauge 0. No user identity or subscription changes.

This was operator-initiated cold handoff, not uninterrupted session migration.
Fresh HTTPS checks pinned to Moscow returned 302 at 10:11:27 and 10:11:45;
checks started between these times failed. Existing VPN sessions were not tracked.
Independent standby capacity or a different handoff design is needed for a
zero-interruption guarantee; do not bind both owners to the same ports.
