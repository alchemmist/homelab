#!/bin/sh
# Run unprivileged with primary.conf and bootstrap.zone in the working directory.
set -eu
[ "$(id -u)" != 0 ]
umask 077
t=$(mktemp -d); pid=''; trap 'if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || :; wait "$pid" || :; fi; rm -rf "$t"' EXIT
cp bootstrap.zone "$t/zone"
printf 'key:\n  - id: syncthing-gui-update\n    algorithm: hmac-sha256\n    secret: %s\n' "$(openssl rand -base64 32)" >"$t/key.conf"
sed "s|/etc/knot/keys/syncthing-gui-update.conf|$t/key.conf|;s|/var/lib/knot/sync-validation.alchemmist.xyz.zone|$t/zone|" primary.conf >"$t/knot.conf"
printf 'server:\n  rundir: %s\n  listen: 127.0.0.1@35467\n  udp-workers: 1\n  tcp-workers: 1\ndatabase:\n  storage: %s\n' "$t" "$t" >>"$t/knot.conf"
/usr/sbin/knotc -c "$t/knot.conf" conf-check
/usr/sbin/knotd -c "$t/knot.conf" >"$t/log" 2>&1 & pid=$!; sleep 2; kill -0 "$pid"
awk '/secret:/{print "key \"syncthing-gui-update\" { algorithm hmac-sha256; secret \"" $2 "\"; };"}' "$t/key.conf" >"$t/update.key"
update() { printf 'server 127.0.0.1 35467\nzone sync-validation.alchemmist.xyz.\nupdate %s\nsend\n' "$1" | nsupdate -k "$t/update.key"; }
for n in node0 node1; do
  name="$n.sync-validation.alchemmist.xyz."
  update "add $name 60 TXT rehearsal"
  for tcp in +tcp +notcp; do test "$(dig @127.0.0.1 -p 35467 "$name" TXT +short "$tcp")" = '"rehearsal"'; done
  update "delete $name TXT"
done
for rr in 'node2.sync-validation.alchemmist.xyz. 60 TXT rejected' 'node0.sync-validation.alchemmist.xyz. 60 A 192.0.2.1'; do
  if update "add $rr" >"$t/rejection" 2>&1; then exit 1; fi
  grep -E "REFUSED|NOTAUTH" "$t/rejection" || { cat "$t/rejection"; exit 1; }
done
printf '%s\n' 'Both allowed TXT updates, UDP/TCP reads, cleanup and both ACL denials passed.'
