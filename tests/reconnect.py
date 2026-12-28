#!/usr/bin/env python3
"""Private V1 reconnect, difficulty and connection diagnostics checks."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from core_fixture import Core
from miner import Miner
from regtest import eventually, ports, process, web
from shares import DIFF_ONE, ordinary


def check(binary, root):
    core = Core(5)
    core.extra = dict(bits='1d00ffff',target=f'{DIFF_ONE:064x}')
    core.publish()
    port, api = ports(2)
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    env.update(POOL_STORAGE_RAW_DAYS='1', POOL_STRATUM_MINIMUM_DIFFICULTY='0.000001',
               POOL_STRATUM_START_DIFFICULTY='8192',
               POOL_STRATUM_SUGGESTED_DIFFICULTY='initial',
               POOL_STRATUM_WORKERS='2')
    diag = lambda: web(api,'/api/v1/diagnostics')
    with core.run():
        cfg = core.config(root,port,api)
        with process([binary,'--config',str(cfg)],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready')['ready'])
            with ExitStack() as stack:
                silent,partial,plain,subscribed,failed = [stack.enter_context(Miner(port)) for _ in range(5)]
                partial.conn.sendall(b'{"id":0,"method":')
                assert plain.request('extranonce.subscribe',[])['error'][0] == 25
                assert subscribed.request('subscribe',[None,None])['result']
                assert failed.request('subscribe',['CGMiner',None])['result']
                assert failed.request('authorize',['not-a-wallet.cpu','secret-for-test'])['error'][0]==24
                with Miner(port) as miner:
                    miner.extra1 = miner.request('subscribe',['miner',None])['result'][1]
                    assert miner.request('authorize',[miner.login,None])['result']
                    job = miner.job()
                    assert miner.difficulty == 8192
                    # Retry is idempotent, including while waiting for a first share.
                    assert miner.request('authorize',[miner.login,'x'])['result']
                    assert miner.request('suggest_difficulty',[0.000001])['result']
                    job = miner.job()
                    assert miner.difficulty == 0.000001
                    assert miner.request('suggest_difficulty',[1])['error'][0]==20
                    stream = ordinary(miner,job,expect_clean=False)
                    proof, _ = next(stream)
                    # Legacy software sends the optional word even without negotiation.
                    assert miner.request('submit',proof+['00002000'])['error'][0] == 20
                    assert miner.request('submit',proof+['00000000'])['result']
                    assert miner.request('submit',proof)['error'][0] == 22
                    for _ in range(7):
                        assert miner.request('submit',next(stream)[0])['result']
                    replacement = miner.job()
                    assert replacement[0] != job[0] and miner.difficulty == 0.000004
                    # Late submissions at the old assignment still receive its exact credit.
                    for _ in range(9):
                        assert miner.request('submit',next(stream)[0])['result']
                    eventually(lambda: web(api,'/api/v1/pool')['accepted']==17)
                    eventually(lambda: diag()['first_shares']['under_15s']==1)
                    assert diag()['first_shares']['waiting']==0
                    assert not core.submissions
                # Each idle connection exercises a different expiry stage.
                eventually(lambda: diag()['sessions']['auth_timeout']==5,timeout=22)
                for peer in [silent,partial,plain,subscribed,failed]:
                    assert not peer.conn.recv(1)
            out = diag()
            assert out['login_timeouts']==dict(silent=1,partial=1,unsubscribed=1,subscribed=1,rejected=1)
            assert out['sessions']['authorized']==1
            assert out['auth_failures']['address']==sum(out['auth_failures'].values())==1
            assert out['invalid_shares']['version']==sum(out['invalid_shares'].values())==1
            assert sum(out['first_shares'].values())==1
            metrics = web(api,'/metrics')
            for line in ['public_pool_first_share_waiting 0',
                         'public_pool_first_shares_total{delay="under_15s"} 1',
                         'public_pool_authorization_failures_total{reason="address"} 1',
                         'public_pool_login_timeouts_total{stage="silent"} 1',
                         'public_pool_invalid_shares_total{reason="version"} 1']:
                assert line+'\n' in metrics, line
            for s in ('not-a-wallet','secret-for-test',miner.login):
                assert s not in json.dumps(out) and s not in metrics
            core.publish()
            eventually(lambda:web(api,'/api/v1/network')['prevhash']==core.tip)
    with sqlite3.connect(root/'pool.db') as conn:
        rows = [json.loads(x) for (x,) in conn.execute('SELECT data FROM accepted')]
        assert len(rows)==17, len(rows)
        assert all(r['assigned']==r['credited']==1 for r in rows)
    print('PASS adaptive difficulty, late credit, optional V1 fields, all five timeout stages and private metrics')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    with tempfile.TemporaryDirectory(prefix='pp-reconnect-') as folder:
        check(parser.parse_args().binary,Path(folder))
