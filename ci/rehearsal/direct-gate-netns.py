"""Fixture-only socket evidence, run in a private loopback-only netns."""
import os
import runpy
import socket
import sys
from pathlib import Path

v = runpy.run_path('tools/watchdog/runtime/direct_sockets.py')
assert sys.argv[3] in ('127.0.0.77','91.189.82.238')
v['expected'].__globals__['PUBLIC'] = sys.argv[3]
want = v['expected']('public')
if sys.argv[1] == 'owned':
    p = Path('/proc') / str(int(sys.argv[2]))
    assert p.joinpath('ns/net').stat().st_ino == Path('/proc/self/ns/net').stat().st_ino
    status = dict(l.split(':', 1) for l in p.joinpath('status').read_text().splitlines() if ':' in l)
    assert set(status['Uid'].split()) == {'65532'} and int(status['CapEff'], 16) == 0
    owned = {int(s[8:-1]) for f in p.joinpath('fd').iterdir() if (s := os.readlink(f)).startswith('socket:[')}
    tables = {n: Path('/proc/net', n).read_text() for n in ('tcp','udp','tcp6','udp6')}
    v['verify']('public', v['listeners'](tables), owned)
    print('verified nine listener inodes; non-root; no effective caps')
else:
    from contextlib import ExitStack
    with ExitStack() as stack:
        for proto, ip, port in want:
            s = stack.enter_context(socket.socket(type=socket.SOCK_STREAM if proto=='tcp' else socket.SOCK_DGRAM))
            if proto=='tcp': s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            s.bind((ip,port))
            if proto=='tcp': s.listen(1)
        print('nine simultaneous fresh binds; TCP listen verified')
