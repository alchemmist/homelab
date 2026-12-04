# Fixed HOME SOA payload witness (Linux)

Build in this directory with `CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build
-mod=readonly -trimpath -o /tmp/vpn-payload-check .` (one command). Run only
inside the disposable test namespace, after independently verifying the link
is the authorized synthetic WireGuard or AmneziaWG tunnel, its peer and private
Moscow endpoint. Supply `wg-proof` or `awg-proof` as the sole argument. Do not
rename a real interface or create a route on the host. This utility configures
nothing, loads no profile and does not discover a server or read credentials.

Each socket must successfully bind to the named interface before connecting to
HOME's fixed IPv4:53. No OS resolver, redirect, alternate upstream, retry or
unbound socket. Both transports must return matching query ID/name/class, AA,
NOERROR and the expected SOA owner, MNAME, RNAME and nonzero serial. A serial
can change between reads. Output contains only transport, verdict and serial.

The amd64 unit binary passed in a fresh user/network namespace on socrat-4.
A local synthetic SOA server reached through a fixture loopback named wg-proof
passed both transports; selecting absent awg-proof failed both with the same
server still up. No host routing changes, production DNS traffic or VPN profile;
temporary node binaries and server were removed. The fixture proves explicitly
bound I/O and parser behavior, not a tunnel handshake or end-to-end availability.
For acceptance also verify fresh peer traffic, fixed outer source port across
rollback, direct-path negative control and revocation of both synthetic peers.

An optional second argument `ns3` selects the exact Moscow authority instead
of HOME (`home`, also the default). The witness namespace must have the
corresponding /32 via the test interface. No free-form endpoint is accepted.
The negative output distinguishes timeout, refusal, invalid answer and other
I/O failure; none counts as success. Do not equate an authority timeout alone
with loss of a tunnel when the independently bound HTTPS request succeeded.
