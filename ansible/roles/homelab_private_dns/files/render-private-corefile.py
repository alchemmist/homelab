#!/usr/bin/env python3
"""Compile reviewed mesh DNS records to an isolated CoreDNS runtime directory."""

import argparse
import ipaddress
import re
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='/etc/homelab-private-dns.conf', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--test-port', type=int)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(exist_ok=True)
    entries = {}
    locals_ = set()
    upstreams = []
    listener = None
    port = None
    lines = args.config.read_text().splitlines()
    for snippet in sorted(Path('/etc/homelab-private-dns.d').glob('*.conf')):
        lines.extend(snippet.read_text().splitlines())
    for line in map(str.strip, lines):
        if not line or line.startswith('#') or line in {'conf-dir=/etc/homelab-private-dns.d,*.conf','bind-dynamic','except-interface=lo','no-resolv','no-hosts','domain-needed','bogus-priv'}:
            continue
        key, _, value = line.partition('=')
        if key == 'server':
            upstreams.append(str(ipaddress.IPv4Address(value)))
        elif key == 'listen-address':
            listener = ipaddress.IPv4Address(value)
        elif key == 'port':
            port = int(value)
        elif key == 'local':
            locals_.add(value.strip('/'))
        elif key == 'host-record':
            name, *ips = value.split(',')
            if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', name) or not ips:
                raise ValueError('Invalid host record')
            entries.setdefault(name, []).extend(ipaddress.IPv4Address(ip) for ip in ips)
        else:
            raise ValueError(f'Unsupported mesh DNS directive: {key}')
    if locals_ != set(entries) or not entries or not listener or not listener.is_private or port != 53:
        raise ValueError('Incomplete mesh source')
    bind = '127.0.0.1' if args.test_port else str(listener)
    port = args.test_port or port
    zones = {n: [f'@ IN A {ip}' for ip in ips] for n, ips in entries.items()}
    for n, ips in entries.items():
        for ip in ips:
            zones.setdefault(ip.reverse_pointer, [f'@ IN PTR {n}.'])
    blocks = []
    for n, records in zones.items():
        zone = root / (n + '.zone')
        zone.write_text('\n'.join(['$TTL 0', f'@ IN SOA localhost. hostmaster.localhost. 1 60 60 3600 0', '@ IN NS localhost.', *records, '']))
        blocks.append(f'{n}:{port} {{\n bind {bind}\n file {zone}\n}}')
    forward = 'forward . ' + ' '.join(upstreams) if upstreams else 'template ANY ANY {\n rcode REFUSED\n }'
    blocks.append(f'.:{port} {{\n bind {bind}\n template IN ANY {{\n match ^[^.]+[.]$\n rcode NXDOMAIN\n fallthrough\n }}\n {forward}\n}}')
    for suffix in ['10', '168.192', *(f'{x}.172' for x in range(16, 32))]:
        blocks.append(f'{suffix}.in-addr.arpa:{port} {{\n bind {bind}\n template ANY ANY {{\n rcode NXDOMAIN\n }}\n}}')
    (root / 'Corefile').write_text('\n'.join(blocks) + '\n')


if __name__ == '__main__':
    main()
