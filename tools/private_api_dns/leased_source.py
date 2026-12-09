"""Serve one verified DNS generation on loopback for its remaining lease only."""

import argparse
import ipaddress
import json
import os
import re
import subprocess
import time
from pathlib import Path

from tools.private_api_dns.lease import admit
from tools.private_api_dns.shadow import NAME, SITES


def readback(port: int, record_type: str) -> tuple[str, ...]:
    """Query the staged local authority without using a host resolver."""
    result = subprocess.check_output(
        ['dig', '@127.0.0.1', '-p', str(port), '+time=1', '+tries=1', '+short', NAME, record_type],
        text=True, timeout=2,
    )
    return tuple(result.splitlines())


def corefile(site: str, port: int) -> str:
    """Answer only the admitted API name on loopback, without cache or forwarding."""
    if not 1024 <= port <= 65535:
        raise ValueError('Expected an unprivileged port')
    exact = '^' + re.escape(NAME) + r'\.$'
    return (f'.:{port} {{\n bind 127.0.0.1\n template IN A {{\n match {exact}\n'
            f' answer "{NAME}. 0 IN A {SITES[site]}"\n fallthrough\n }}\n'
            f' template IN ANY {{\n match {exact}\n rcode NOERROR\n fallthrough\n }}\n'
            ' template ANY ANY {\n rcode REFUSED\n }\n}\n')


def serve(snapshot: Path, stage: int, port: int, engine: str = 'coredns') -> None:
    """Replace this process with a TTL-bounded responder; never trust a persisted grant."""
    if not (1024 <= stage <= 65535 and 1024 <= port <= 65535 and stage != port):
        raise ValueError('Expected distinct unprivileged ports')
    data = json.loads(snapshot.read_text())
    generation = data['generation']
    if type(generation) is not int or generation < 1:
        raise ValueError('Invalid generation')
    marker = (f'"{generation}"',)
    if readback(stage, 'TXT') != marker:
        raise ValueError('Staged generation mismatch')
    addresses = readback(stage, 'A')
    if readback(stage, 'TXT') != marker:
        raise ValueError('Staged generation changed')
    start = time.monotonic()
    lease = admit(data['reports'], generation, generation, addresses,
                  now=int(time.time()), monotonic=start)
    if lease is None:
        raise ValueError('No verified fresh grant')
    remaining = int(lease.deadline - time.monotonic())
    if remaining < 1:
        raise ValueError('Grant expired before activation')
    if engine == 'coredns':
        fd = os.memfd_create('private-api-corefile', 0)
        os.write(fd, corefile(lease.site, port).encode())
        os.lseek(fd, 0, os.SEEK_SET)
        remaining = int(lease.deadline - time.monotonic())
        if remaining < 1:
            raise ValueError('Grant expired before activation')
        os.execvp('timeout', ['timeout', '-s', 'KILL', str(remaining), 'coredns',
                              '-conf', f'/proc/self/fd/{fd}'])
    if engine != 'dnsmasq':
        raise ValueError('Unknown responder')
    addr = ipaddress.IPv4Address(SITES[lease.site])
    os.execvp('timeout', ['timeout', '-s', 'KILL', str(remaining), 'dnsmasq', '--keep-in-foreground',
              '--conf-file=/dev/null', '--no-hosts', '--no-resolv', '--bind-interfaces',
              '--listen-address=127.0.0.1', f'--port={port}', '--pid-file=',
              f'--local=/{NAME}/', f'--host-record={NAME},{addr},0'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--stage', type=int, required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--engine', choices=('coredns', 'dnsmasq'), default='coredns')
    args = parser.parse_args()
    serve(args.snapshot, args.stage, args.port, args.engine)
