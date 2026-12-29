#!/usr/bin/env python3
"""Check miner TCP progress independently of the time between shares."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time

from core_fixture import Core
from miner import Miner
from regtest import eventually, ports, process, web


def run(root):
    port, api = ports(2)
    core = Core(1)
    env = {k: v for k, v in os.environ.items() if not k.startswith('POOL_')}
    env.update(POOL_STRATUM_TCP_USER_TIMEOUT_SECONDS='30',
               POOL_STRATUM_IDLE_TIMEOUT_SECONDS='3600')

    def connections():
        return web(api, '/api/v1/pool')['connected']

    with core.run():
        cfg = core.config(root, port, api)
        with process(['build/public-pool', '--config', str(cfg)], root/'pool.log', env):
            eventually(lambda: web(api, '/health/admit')['admit'])
            with Miner(port) as quiet, socket.socket() as stalled:
                quiet.start()
                # A small receive window fills after several jobs. The pool's
                # own output queue still fits in the kernel send buffer.
                stalled.settimeout(5)
                stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
                stalled.setsockopt(socket.IPPROTO_TCP, socket.TCP_WINDOW_CLAMP, 1024)
                stalled.connect(('127.0.0.1', port))
                started = time.monotonic()
                for i, (method, args) in enumerate([
                    ('subscribe', ['private/test']), ('authorize', [quiet.login + '2', 'x'])
                ], 1):
                    msg = dict(id=i, method='mining.' + method, params=args)
                    stalled.sendall(json.dumps(msg).encode() + b'\n')
                eventually(lambda: connections() == 2)
                for _ in range(8):
                    core.publish()
                    assert quiet.job()[-1]
                eventually(lambda: connections() == 1, timeout=50)
                elapsed = time.monotonic() - started
                assert elapsed >= 29, elapsed
                # This miner acknowledged the traffic but has never submitted.
                core.publish()
                job = quiet.job()
                assert quiet.request('submit', quiet.solve(job)[0])['result']
                sessions = web(api, '/api/v1/diagnostics')['sessions']
                assert sessions['idle_timeout'] == sessions['write_timeout'] == 0, sessions
                print(f'PASS stalled peer expired in {elapsed:.1f}s, quiet peer kept mining')


if __name__ == '__main__' and sys.platform == 'linux':
    with tempfile.TemporaryDirectory(prefix='pp-tcp-') as tmp:
        run(Path(tmp))
