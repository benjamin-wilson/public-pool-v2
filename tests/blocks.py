#!/usr/bin/env python3
"""Validate a nontrivial, fee-bearing SegWit block with real regtest Core."""
import argparse
import json
import os
import sqlite3
import subprocess
from pathlib import Path
import tempfile

from fees import fill
from miner import Miner, base58
from regtest import Node, eventually, ports, process, web

EXA_50 = 50 * 10**18
TARGET_ONE_DIFFICULTY = 65535 << 208


def run(args,root):
    node = Node(root,True)
    with node.start():
        eventually(lambda:node('getblockchaininfo'))
        node('createwallet','local')
        address = node('getnewaddress','','bech32m')
        node('unloadwallet','local')
        funds = base58(17)
        port,api = ports(2)
        path = root/'large.toml'
        path.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
zmq_hashblock="{node.zmq}"
[stratum]
listen="127.0.0.1:{port}"
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'block.db'))}
raw_days=14
''')
        env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
        if args.server:
            env.update(POOL_STORAGE_POSTGRES=os.environ['POOL_STORAGE_POSTGRES'], POOL_PROFILE='server',
                       POOL_STRATUM_WORKERS='2')
        data = fill(node,funds,args.transactions)
        expected = [t['txid'] for t in data['transactions']]
        assert data['coinbasevalue']==5000000000+args.transactions*1500
        with process([args.binary,'--config',str(path)],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready'))
            with Miner(port,address+'.full') as miner:
                baseline = miner.start(f'd={EXA_50}')
                assert miner.difficulty == EXA_50
                route = '/api/v1/miners/'+address
                eventually(lambda:any(w['difficulty_micro']==str(EXA_50*10**6) for w in web(api,route)['workers']))
                tip = node('generateblock',funds,'[]')['hash']
                job = miner.job()
                assert job[1]!=baseline[1] and job[-1] and len(job[4])==args.transactions.bit_length()
                state = web(api,'/api/v1/network')
                assert state['transactions']==args.transactions and state['prevhash']==tip
                assert state['bits'] == job[6] == '207fffff'
                assert state['target'] == '7fffff' + '00'*29
                proof,digest = miner.solve(job)
                assert int(digest,16) > TARGET_ONE_DIFFICULTY // EXA_50
                assert miner.request('submit',proof)['result']
                assert miner.job()[-1]
                block = node('getblock',digest,1)
                assert block['tx'][1:]==expected
                coinbase = node('getrawtransaction',block['tx'][0],1,digest)
                payout,commitment = coinbase['vout']
                assert payout['scriptPubKey']['address']==address
                assert commitment['scriptPubKey']['hex']==data['default_witness_commitment']
                assert round(payout['value']*1e8)==data['coinbasevalue']
                assert not node('getrawmempool')
                assert node('getbestblockhash') == digest
                assert web(api,'/api/v1/pool')['hashrate'] == 0
                print(f'PASS Core accepted {args.transactions} fee transactions, {block["weight"]} weight, '
                      f'{args.transactions*1500} sat fees to P2TR, first clean job built in {state["build_us"]} us')
                assert miner.request('suggest_difficulty',[TARGET_ONE_DIFFICULTY+1])['error'][0] == 20
                assert miner.request('suggest_difficulty',[TARGET_ONE_DIFFICULTY])['result']
                hard = miner.job()
                assert miner.difficulty == TARGET_ONE_DIFFICULTY
                proof2, second = miner.solve(hard)
                assert int(second, 16) > 1 and miner.request('submit',proof2)['result']
                assert miner.job()[-1] and node('getbestblockhash') == second
                eventually(lambda:web(api,route)['accepted']==2)
                record = web(api,route)
                assert record['hashrate'] == 0
                assert record['workers'][0]['difficulty'] == TARGET_ONE_DIFFICULTY
                assert record['workers'][0]['difficulty_micro'] == str(TARGET_ONE_DIFFICULTY*10**6)
                if args.server:
                    eventually(lambda:any(w['accepted']==2 for w in web(api,route+'/history?range=1h')['workers']),20)
                    assert web(api,route+'/history?range=1h')['workers'][0]['credited_micro']=='0'
        with sqlite3.connect(root/'block.db') as db:
            for h, assigned in [(digest,EXA_50),(second,TARGET_ONE_DIFFICULTY)]:
                if not args.server:
                    share = json.loads(db.execute('SELECT data FROM accepted WHERE hash=?',(h,)).fetchone()[0])
                    assert share['candidate'] and share['credited'] == 0
                    assert share['assigned'] == assigned * 10**6, share
                assert db.execute('SELECT count(*) FROM blocks WHERE hash=?',(h,)).fetchone() == (1,)
        audit = subprocess.check_output([args.binary,'audit',address,'--show-shares','--config',str(path)],env=env)
        rows = [json.loads(line) for line in audit.splitlines()]
        assert rows.pop() == dict(verified=2,credited_micro='0')
        for row in rows:
            assert row['actual_micro'] == str((TARGET_ONE_DIFFICULTY * 10**6) // int(row['share']['hash'],16))
            assert row['assigned_micro'] == str(row['share']['assigned']) and row['credited_micro'] == '0'
        assert {r['share']['hash']:r['share']['assigned'] for r in rows} == {
            digest:EXA_50*10**6,second:TARGET_ONE_DIFFICULTY*10**6}
        print('PASS 50 exadiff and target-one assignments, two exact Core blocks, zero credit and offline audit')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--transactions',type=int,default=253)
    parser.add_argument('--server',action='store_true',help='use the disposable TimescaleDB from tests/server.py')
    parser.add_argument('--binary',default='build/public-pool')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-block-') as tmp:
        run(args,Path(tmp))
