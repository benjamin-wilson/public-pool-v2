#!/usr/bin/env python3
"""End-to-end ranking and storage recovery on a private, empty deployment."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from core_fixture import Core
from miner import Miner, base58
from regtest import eventually, ports, process, web
from shares import DIFF_ONE, ordinary


def run(binary, root, server):
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    if server:
        env.update(POOL_STORAGE_POSTGRES=os.environ['POOL_STORAGE_POSTGRES'],POOL_PROFILE='server',
                   POOL_STRATUM_WORKERS='2')
    env.update(POOL_STORAGE_RAW_DAYS='14' if server else '0',POOL_STRATUM_MINIMUM_DIFFICULTY='0.000001')
    core = Core(4)
    core.extra = dict(bits='1d00ffff',target=f'{DIFF_ONE:064x}')
    core.publish()
    port,api = ports(2)
    results = {}
    board = lambda:web(api,'/api/v1/high-scores')
    # SQLite can open before the first usable Core template arrives.
    ready = lambda:web(api,'/health/admit')['admit']
    db = root/'pool.db'
    with core.run():
        config = core.config(root,port,api)
        cmd = [binary,'--config',str(config)]
        with process(cmd,root/'ranking.log',env):
            eventually(ready,30)
            assert board()==[]
            for i in [*range(13),4,7,4]:
                address = base58(200+i)
                with Miner(port,address+'.private-worker-'+str(len(results))) as miner:
                    agent = 'device'+str(i)
                    advertised = '<img onerror=attack>' if i%2 else agent+'/private-build'
                    miner.extra1 = miner.request('subscribe',[advertised])['result'][1]
                    assert miner.request('suggest_difficulty',[0.000001])['result']
                    assert miner.request('authorize',[miner.login,'x'])['result']
                    candidates = ordinary(miner,miner.job())
                    for _ in range(2):
                        proof,digest = next(candidates)
                        assert miner.request('submit',proof)['result']
                        assert miner.request('submit',proof)['error'][0]==22
                        winner = (int(digest,16),'' if i%2 else agent)
                        results[address] = min(results.get(address,winner),winner)
            assert not core.submissions
            expected = sorted(results.values())[:10]
            def correct():
                rows = board()
                if len(rows)!=10:
                    return False
                for rank,(row,(digest,device)) in enumerate(zip(rows,expected),1):
                    if row['difficulty_micro']!=str(DIFF_ONE*10**6//digest) or row['device']!=device:
                        return False
                    assert row['rank']==rank and row['at']>0
                    assert abs(row['best']/(DIFF_ONE/digest)-1)<1e-12
                    assert set(row)=={'at','rank','device','best','difficulty_micro'}
                return rows
            saved = eventually(correct)
            assert 'private' not in json.dumps(saved) and 'img' not in json.dumps(saved)
            core.publish()
        with sqlite3.connect(db) as con:
            snapshot = json.loads(con.execute('SELECT data FROM high_scores').fetchone()[0])
            assert len(snapshot)==10 and len({s['address'] for s in snapshot})==10
            assert con.execute('SELECT count(*) FROM accepted').fetchone()[0]==0
            assert con.execute('SELECT count(*) FROM outbox').fetchone()[0]==0
        with process(cmd,root/'restart.log',env):
            eventually(ready,30)
            assert board()==saved
        if server:
            # The local journal is disposable only once replication is complete.
            env['POOL_STORAGE_PATH'] = str(root/'new-journal.db')
            with process(cmd,root/'replacement.log',env):
                eventually(ready,30)
                assert board()==saved
        else:
            # A pre-upgrade database without raw history has no dates or devices.
            with sqlite3.connect(db) as con:
                con.execute('DROP TABLE high_scores')
            with process(cmd,root/'migration.log',env):
                eventually(ready)
                upgraded = board()
                assert len(upgraded)==10
                for old,new in zip(saved,upgraded):
                    assert abs(old['best']/new['best']-1)<1e-12
                    assert not new['at'] and not new['device'] and not new['difficulty_micro']
    print('PASS','server' if server else 'standalone','top 10 across 13 addresses, duplicate rejection, redaction, restart and recovery')


if __name__=='__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--binary',default='build/public-pool')
    p.add_argument('--server',action='store_true')
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-ranking-') as tmp:
        run(args.binary,Path(tmp),args.server)
