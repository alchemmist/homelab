#!/bin/bash
# Install alongside the existing parent, without restarting Knot or replacing its zone.
set -euo pipefail
[[ $(hostname -s) == socrat-4 && $EUID == 0 ]]
umask 077
cd "$(dirname "$0")"
c=/etc/knot/knot.conf
inc=/etc/knot/syncthing-validation.conf
key=/etc/knot/keys/syncthing-gui-update.conf
zone=/var/lib/knot/sync-validation.alchemmist.xyz.zone
[[ ! -e $inc && ! -e $key && ! -e $zone && ! -e $c.before-private-gui ]]
/usr/sbin/knotc zone-status alchemmist.xyz >/dev/null
install -d -m 0750 -o root -g knot /etc/knot/keys
{ printf 'key:\n  - id: syncthing-gui-update\n    algorithm: hmac-sha256\n    secret: '; openssl rand -base64 32; } > "$key"
chown root:knot "$key"; chmod 0640 "$key"
install -o knot -g knot -m 0640 bootstrap.zone "$zone"
install -o root -g knot -m 0640 primary.conf "$inc"
cp -p "$c" "$c.before-private-gui"
t=$(mktemp /etc/knot/.private-gui.XXXXXX); trap 'rm -f "$t"' EXIT
cp -p "$c" "$t"; printf '\ninclude: %s\n' "$inc" >>"$t"
/usr/sbin/knotc -c "$t" conf-check
mv "$t" "$c"
if ! /usr/sbin/knotc reload || ! /usr/sbin/knotc zone-status sync-validation.alchemmist.xyz; then
  cp -p "$c.before-private-gui" "$c"; /usr/sbin/knotc reload; exit 1
fi
/usr/sbin/knotc zone-status alchemmist.xyz
