"""Run inside a permitted rehearsal probe Pod; never fall back to public DNS."""

import argparse
import http.client
import ipaddress
import socket
import ssl

SERVICE = "traefik-moscow.traefik-moscow.svc.cluster.local."
HOSTS = ("alchemmist.xyz", "www.alchemmist.xyz")
TITLE = b"<title>Personal blog of Anton Grishin</title>"


def service_ip(value: str) -> str:
    """Accept only an IPv4 address in the Socrat Service CIDR."""
    address = ipaddress.ip_address(value)
    if address not in ipaddress.ip_network("10.43.0.0/16"):
        msg = "Expected the private Moscow Service ClusterIP"
        raise ValueError(msg)
    return str(address)


def resolve_service() -> str:
    """Validate the entire absolute DNS answer before dialing a numeric address."""
    answers = socket.getaddrinfo(SERVICE, 443, type=socket.SOCK_STREAM)
    addresses = {service_ip(str(row[4][0])) for row in answers}
    if len(addresses) != 1:
        msg = "Expected one private Service address"
        raise ValueError(msg)
    return addresses.pop()


def probe(host: str, address: str) -> bool:
    """Connect to the Service IP; verify public hostname, TLS chain and blog content."""
    context = ssl.create_default_context()
    with (
        socket.create_connection((service_ip(address), 443), timeout=5) as raw,
        context.wrap_socket(raw, server_hostname=host) as secured,
    ):
        secured.sendall(
            f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode("ascii")
        )
        with http.client.HTTPResponse(secured) as response:
            response.begin()
            return response.status == http.HTTPStatus.OK and TITLE in response.read(256 * 1024)


def main() -> int:
    """Return failure for either hostname without logging response bodies or secrets."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "service_ip", type=service_ip, nargs="?", help="Explicit legacy baseline only"
    )
    args = parser.parse_args()
    try:
        address = args.service_ip if args.service_ip is not None else resolve_service()
    except (OSError, ValueError) as error:
        print(f"Private Service resolution failed ({type(error).__name__})")
        return 1
    ok = True
    for host in HOSTS:
        try:
            passed = probe(host, address)
        except (OSError, http.client.HTTPException) as error:
            print(f"{host}: failed ({type(error).__name__})")
            ok = False
        else:
            print(f"{host}: {'passed' if passed else 'wrong status or content'}")
            ok = ok and passed
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
