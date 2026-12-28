#!/usr/bin/env python3
"""Check mining while SQLite is missing or locked, then verify the stored blocks."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import tempfile
import urllib.error

from miner import Miner, base58, credit
from regtest import Node, eventually, ports, process, web


def run(binary, root, server):
    node = Node(root, True)
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    if server:
        env.update(POOL_PROFILE='server', POOL_STORAGE_POSTGRES=os.environ['POOL_STORAGE_POSTGRES'])
    state = root/'missing'/'pool.sqlite3'
    config = root/'pool.toml'
    port, api = ports(2)
    address = base58(secrets.randbits(160))

    def pool():
        return web(api,'/api/v1/pool')

    def degraded():
        view = pool()
        assert not view['storage_ok'] and not view['local_ok']
        assert web(api,'/health/ready')['ready']
        for path in ['/api/v1/blocks','/api/v1/high-scores','/api/v1/hashrate','/api/v1/miners/'+address+'/hashrate']:
            try:
                web(api,path)
                raise AssertionError(f'unexpected success on {path}')
            except urllib.error.HTTPError as err:
                assert err.code==503

    def recovered(hashes):
        eventually(lambda:pool()['storage_ok'])
        def results():
            return {row['hash'] for row in web(api,'/api/v1/blocks') if row['status']=='accepted'}
        eventually(lambda:results()==set(hashes))
        assert pool()['accepted']==len(hashes)
        assert not pool()['missed_events'] and not pool()['missed_shares']

    with node.start():
        eventually(lambda:node('getblockchaininfo'))
        node('generatetoaddress',1,base58(1))
        config.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
zmq_hashblock="{node.zmq}"
[stratum]
listen="127.0.0.1:{port}"
workers=2
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(state))}
raw_days=14
''')
        hashes = []
        with process([binary,'run','--config',str(config)],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready'))
            degraded()
            with Miner(port,address+'.sqlite') as peer:
                def submit(job):
                    proof, digest = peer.solve(job)
                    assert peer.request('submit',proof)['result']
                    hashes.append(digest)
                    job = peer.job()
                    assert job[-1] and node('getbestblockhash')==digest
                    eventually(lambda:pool()['accepted']==len(hashes))
                    return job
                # Re-entering the normal storage path must drain the queued
                # recipe, share and status updates in dependency order.
                second = submit(peer.start('d=32'))
                degraded()
                assert pool()['queued_writes'] >= 2
                state.parent.mkdir()
                recovered(hashes)
                with closing(sqlite3.connect(state)) as lock:
                    lock.execute('BEGIN IMMEDIATE')
                    submit(second)
                    eventually(lambda:not pool()['local_ok'])
                    degraded()
                    lock.rollback()
                recovered(hashes)

    with closing(sqlite3.connect(state)) as db:
        assert db.execute('PRAGMA quick_check').fetchone()==('ok',)
        assert db.execute('SELECT COUNT(*) FROM pending_blocks').fetchone()==(0,)
        assert db.execute('SELECT COUNT(*) FROM outbox').fetchone()==(0,)
        assert {row[0] for row in db.execute('SELECT hash FROM blocks')}==set(hashes)
        with closing(sqlite3.connect(root/'backup.sqlite3')) as backup:
            db.backup(backup)
    audit = [binary,'audit',address,'--config',str(config)]
    result = subprocess.check_output(audit,env=env)
    total = sum(credit(digest,32000000) for digest in hashes)
    assert json.loads(result)==dict(verified=2,credited_micro=str(total))
    if not server:
        copyenv = dict(env,POOL_STORAGE_PATH=str(root/'backup.sqlite3'))
        assert subprocess.check_output(audit,env=copyenv)==result
        # Alter one archived nonce on the private backup, leaving the original intact.
        with closing(sqlite3.connect(root/'backup.sqlite3')) as backup:
            backup.execute("""UPDATE accepted SET data=json_set(data,'$.nonce','ffffffff')
                              WHERE hash=?""",(hashes[0],))
            backup.commit()
        failed = subprocess.run(audit,env=copyenv,capture_output=True)
        assert failed.returncode==1 and b'failed header' in failed.stderr
        assert subprocess.check_output(audit,env=env)==result
    print('PASS', 'server' if server else 'standalone',
          'missing journal, SQLite writer lock, uninterrupted Core blocks, recovery and audit')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--server',action='store_true')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pool-local-loss-') as tmp:
        run(args.binary,Path(tmp),args.server)
