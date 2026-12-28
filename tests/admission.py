#!/usr/bin/env python3
"""Admission and disconnect behavior with a local, private Core fixture."""
import argparse
import os
from pathlib import Path
import socket
import tempfile
import urllib.error

from core_fixture import Core
from miner import Miner
from regtest import eventually, ports, process, web


def refused(api):
    try:
        web(api, '/health/admit')
    except urllib.error.HTTPError as error:
        return error.code == 503
    return False


def run(binary, root):
    port, api = ports(2)
    core = Core(1)
    env = {k: v for k, v in os.environ.items() if not k.startswith('POOL_')}
    env.update(POOL_STRATUM_WORKERS='2', POOL_STRATUM_MAX_CONNECTIONS='2',
               POOL_STRATUM_MINIMUM_DIFFICULTY='1', POOL_STRATUM_IDLE_TIMEOUT_SECONDS='3600',
               POOL_WEB_INSTANCE='Example pool', POOL_WEB_STRATUM_ENDPOINT='solo.example.org:3333')

    def diag():
        return web(api, '/api/v1/diagnostics')

    with core.run():
        cfg = core.config(root, port, api)
        with process([binary, '--config', str(cfg)], root/'pool.log', env):
            eventually(lambda: web(api, '/health/admit')['admit'])
            info = web(api, '/api/v1/pool')
            assert info['instance'] == 'Example pool' and info['stratum_port'] == port
            assert info['stratum_endpoint'] == 'solo.example.org:3333'
            with Miner(port) as miner:
                miner.start('d=0.01')
                assert miner.difficulty == 1
                assert miner.request('authorize', [miner.login, 'x'])['result']
                assert miner.request('suggest_difficulty', [0.1])['result']
                job = miner.job()
                assert miner.difficulty == 1
                unknown = [miner.login, '999999', '0'*16, job[7], '12345678']
                assert miner.request('submit', unknown)['error'][0] == 21
                with Miner(port) as pending:
                    assert pending.request('authorize', ['invalid', 'x'])['error'][0] == 25
                    eventually(lambda: refused(api))
                    assert web(api, '/health/ready')['ready']
                    with socket.create_connection(('127.0.0.1', port), timeout=3) as overflow:
                        assert not overflow.recv(1)
                    eventually(lambda: diag()['refusals']['capacity'] == 1)
                    assert diag()['active'] == diag()['capacity'] == 2
                    assert 'public_pool_admitting 0' in web(api, '/metrics')
                    pending.conn.settimeout(20)
                    assert not pending.conn.recv(1)
                eventually(lambda: web(api, '/health/admit')['admit'])
                with socket.create_connection(('127.0.0.1', port), timeout=3) as broken:
                    broken.sendall(b'a' * 8193)
                    assert not broken.recv(1)
                eventually(lambda: diag()['sessions']['closed_before_auth'] == 2)
                # Neither a capacity refusal nor a malformed peer drains an existing session.
                assert miner.request('extranonce.subscribe', [])['result']
                assert web(api, '/api/v1/pool')['connected'] == 1
            eventually(lambda: diag()['sessions']['closed_after_auth'] == 1)
            d = diag()
            s = d['sessions']
            assert d['active'] == 0 and d['workers_reporting'] == 2
            assert d['dropped'] == 2 and s['opened'] == 3 and s['authorized'] == 1
            assert s['failed_authorizations'] == s['auth_timeout'] == 1
            assert d['auth_failures']['unsubscribed'] == sum(d['auth_failures'].values()) == 1
            assert d['login_timeouts']['rejected'] == sum(d['login_timeouts'].values()) == 1
            assert d['first_shares']['closed_without_share'] == sum(d['first_shares'].values()) == 1
            assert s['protocol_limit'] == s['peer_or_read_error'] == 1
            assert s['write_failure'] == s['write_timeout'] == s['idle_timeout'] == 0
            assert d['rejections']['unknown_job'] == sum(d['rejections'].values()) == 1
            metrics = web(api, '/metrics')
            assert 'public_pool_rejections_total{reason="unknown_job"} 1\n' in metrics
            assert 'public_pool_refusals_total{reason="capacity"} 1\n' in metrics
            assert 'public_pool_session_closed_after_auth_total 1\n' in metrics
            assert 'public_pool_admitting 1\n' in metrics
            assert miner.login not in str(d) and miner.login not in metrics
    print('PASS capacity fallback, existing miner continuity, idle login deadline, difficulty floor and diagnostics')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/public-pool')
    with tempfile.TemporaryDirectory(prefix='pp-admission-') as folder:
        run(parser.parse_args().binary, Path(folder))
