#!/usr/bin/env python3
"""Exercise ordinary (non-block) shares and paginated audits on a private mock chain."""
import argparse
import json
import os
from pathlib import Path
import secrets
import struct
import subprocess
import tempfile
import time

from core_fixture import Core
from miner import Miner, base58, sha256d
from regtest import eventually, ports, process, web

# Difficulty 0.000001 permits a small deterministic local test workload.
DIFF_ONE = 0xffff << 208
N = 525


def ordinary(peer,job,*,expect_clean=True):
    """Exercise independently serialized headers. Never send work outside the fixture."""
    assert peer.conn.getpeername()[0]=='127.0.0.1'
    return ordinary_fixture(peer.login,peer.extra1,job,expect_clean=expect_clean)


def ordinary_fixture(login,extra1,job,*,expect_clean=True):
    ident,prev,one,two,branch,version,bits,when,clean = job
    assert bits=='1d00ffff' and clean is expect_clean
    extra = '0badf00d00000001'
    root = sha256d(bytes.fromhex(one+extra1+extra+two))
    for sibling in branch:
        root = sha256d(root+bytes.fromhex(sibling))
    parent = b''.join(bytes.fromhex(prev[i:i+8])[::-1] for i in range(0,64,8))
    header = struct.pack('<I',int(version,16))+parent+root+struct.pack('<II',int(when,16),int(bits,16))
    assert len(header)==76
    for nonce in range(20000000):
        digest = sha256d(header+struct.pack('<I',nonce))
        if DIFF_ONE<int.from_bytes(digest,'little')<=DIFF_ONE*1000000:
            yield [login,ident,extra,when,f'{nonce:08x}'],digest[::-1].hex()


def run(binary,root,server):
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    if server:
        env.update(POOL_STORAGE_POSTGRES=os.environ['POOL_STORAGE_POSTGRES'],POOL_PROFILE='server',POOL_STRATUM_WORKERS='2')
    env.update(POOL_STORAGE_RAW_DAYS='14',POOL_STRATUM_MINIMUM_DIFFICULTY='0.000001')
    core = Core(5)
    core.extra = dict(bits='1d00ffff',target=f'{DIFF_ONE:064x}')
    core.publish()
    address = base58(secrets.randbits(160))
    worker = "bench'unit"
    port,api = ports(2)
    hashes = set()
    with core.run():
        path = core.config(root,port,api)
        with process([binary,'--config',str(path)],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready'))
            with Miner(port,address+'.'+worker) as peer:
                # Include the common five-field submit without BIP310.
                peer.extra1 = peer.request('subscribe',['fixture/1.0'])['result'][1]
                assert peer.request('suggest_difficulty',[0.000001])['result']
                assert peer.request('authorize',[peer.login,'x'])['result']
                job = peer.job()
                assert peer.difficulty==0.000001
                items = ordinary(peer,job)
                for i in range(N):
                    proof,digest = next(items)
                    if i%50==0 and i:
                        time.sleep(1.05)
                    assert peer.request('submit',proof)['result']
                    hashes.add(digest)
                assert peer.request('submit',proof)['error'][0]==22
                assert not core.submissions and len(hashes)==N
                eventually(lambda:web(api,'/api/v1/pool')['accepted']==N)
                pool = web(api,'/api/v1/pool')
                assert pool['active_workers']==1 and pool['connected']==1
                assert pool['rejected']==1 and pool['stale']==0 and pool['missed_events']==0
                assert pool['missed_shares']==0 and pool['best']>=1e-6
                if not server:
                    board = eventually(lambda:web(api,'/api/v1/high-scores'))
                    assert len(board)==1 and board[0]['device']=='fixture'
                    assert board[0]['difficulty_micro']==str(DIFF_ONE*10**6//int(min(hashes),16)), board
                    assert board[0]['best']==pool['best']
                    assert address not in json.dumps(board) and worker not in json.dumps(board)
                assert 300 <= pool['hashrate_window_seconds'] < 360
                expected_rate = N * 1e-6 * 2**32 / 60
                eventually(lambda:abs(web(api,'/api/v1/pool')['hashrate_60s']/expected_rate-1)<1e-9)
                miner = web(api,'/api/v1/miners/'+address)
                assert miner['accepted']==N and miner['workers'][0]['worker']==worker
                assert miner['active_workers']==1 and miner['workers'][0]['active']
                assert miner['workers'][0]['last_credited_share']==miner['workers'][0]['last_share']
                assert miner['hashrate']>0
                session = miner['workers'][0]['session']
            eventually(lambda:web(api,'/api/v1/miners/'+address)['connected']==0)
            assert web(api,'/api/v1/pool')['active_workers']==0
            # New work commits the remaining partial standalone snapshot.
            # Without a template change this can take up to 30 seconds.
            core.publish()
            def recorded():
                history = web(api,'/api/v1/miners/'+address+'/history?range=1h')['workers']
                return history and history[0]['accepted']==N and history[0]
            item = eventually(recorded)
            assert item['worker']==worker and item['credited_micro']==str(N), item
            assert abs(item['best']/miner['best']-1)<1e-10, item
    # Both the pool and the node are gone. Read a consistent stored snapshot.
    cmd = [binary,'audit',address,'--config',str(path),'--show-shares','--session',session,'--worker',worker]
    lines = subprocess.check_output(cmd,env=env,text=True,timeout=30).splitlines()
    assert json.loads(lines.pop())==dict(verified=N,credited_micro=str(N))
    assert len(lines)==N
    for line in lines:
        row = json.loads(line)
        assert not row['share']['candidate']
        digest = sha256d(bytes.fromhex(row['header']))[::-1].hex()
        assert digest==row['share']['hash']
        assert row['actual_micro'] == str(((65535 << 208) * 10**6) // int(digest,16))
        assert row['assigned_micro']==row['credited_micro']=='1'
        hashes.remove(digest)
    assert not hashes
    print('PASS','server' if server else 'standalone',N,'ordinary shares, five-parameter submit, duplicate rejection, multi-page offline audit')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--server',action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-shares-') as tmp:
        run(args.binary,Path(tmp),args.server)
