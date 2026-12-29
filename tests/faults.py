#!/usr/bin/env python3
"""Private synthetic RPC errors and reorgs that are hard to force on Core."""
import argparse
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import subprocess
import urllib.error

from core_fixture import Core
from miner import Miner
from regtest import eventually, ports, process, web


def status(api, digest):
    return next((b['status'] for b in web(api,'/api/v1/blocks') if b['hash']==digest),None)


def unavailable(api):
    try:
        web(api,'/health/ready')
        return False
    except urllib.error.HTTPError as exc:
        return exc.code == 503


def run(binary,root):
    core = Core(3)
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    listen, api = ports(2)
    with core.run():
        command = [binary,'--config',str(core.config(root,listen,api))]
        core.ibd = True
        with process(command,root/'initial.log',env):
            eventually(lambda:unavailable(api))
            assert web(api,'/health/live')['live']
            assert web(api,'/api/v1/network') is None
            core.ibd = False
            eventually(lambda:web(api,'/health/ready'))
            with Miner(listen) as peer:
                first = peer.start('d=50000000000000000000')
                assert peer.difficulty==50*10**18
                assert core.longpolling.wait(3)
                core.publish(height=core.height)
                second = peer.job()
                assert second[1]!=first[1] and second[-1]
                core.submission='lost'
                late, digest=peer.solve(first)
                assert peer.request('submit',late)['error'][0]==21
                eventually(lambda:status(api,digest)=='accepted')
                assert [x[0] for x in core.submissions]==[digest]
                assert web(api,'/api/v1/pool')['accepted']==0
                assert web(api,'/api/v1/pool')['stale']==1
                print('PASS sync gate, late candidate, missing submission reply and no stale credit')
                core.submission='offline'
                proof, solution=peer.solve(second)
                assert peer.request('submit',proof)['result']
                eventually(lambda:status(api,solution)=='unknown')
                summary = web(api,'/api/v1/pool')
                assert not any(summary[key] for key in ['dispatch_errors','missed_block_writes','retry_bytes'])
                # The independent recovery task can also run at startup
                # or on a new generation while the node is still offline.
                # Require both initial delivery attempts and force a retry.
                assert len(core.submissions)>=3
                offline = len(core.submissions)
                core.publish()
                eventually(lambda:len(core.submissions)>=offline+2,10)
                with sqlite3.connect(root/'pool.db') as db:
                    assert db.execute('SELECT hash,body FROM pending_blocks').fetchall()==[core.submissions[-1]]

        # Record the count after shutdown so any outage retries are
        # distinguishable from the one successful restart submission.
        before_restart = len(core.submissions)
        assert core.submissions[1][0]==solution
        assert all(item==core.submissions[1] for item in core.submissions[2:])
        core.submission='ok'
        with process(command,root/'restarted.log',env):
            eventually(lambda:status(api,solution)=='accepted',25)
            assert len(core.submissions)==before_restart+1 and core.submissions[-1]==core.submissions[1]
            with sqlite3.connect(root/'pool.db') as db:
                assert db.execute('SELECT COUNT(*) FROM pending_blocks').fetchone()[0]==0
            print('PASS 50-exadiff job recovered the exact block after an RPC outage and retired the local copy')
            core.known[solution]=-1
            core.publish(height=core.height)
            eventually(lambda:status(api,solution)=='orphaned',10)
            core.known[solution]=2
            core.publish()
            eventually(lambda:status(api,solution)=='accepted',10)
            print('PASS orphan and restoration reconciliation')
            core.failed=True
            eventually(lambda:unavailable(api),12)
            assert web(api,'/health/live')['live']
            core.failed=False
            core.publish()
            eventually(lambda:web(api,'/health/ready'),10)
            eventually(lambda:web(api,'/api/v1/network')['prevhash']==core.tip)
            print('PASS node outage, live API, readiness and automatic recovery')



def transitions(binary, root):
    core = Core(3)
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    listen, api = ports(2)
    with core.run():
        path = core.config(root,listen,api)
        for override in [dict(bits='1d00ffff'),dict(target='ff'*32),dict(height=0),dict(target=''),
                         dict(bits='00000000'),dict(bits='21010000'),dict(bits='1d80ffff'),
                         dict(height=2**63),dict(height=2**64),dict(height=-1),
                         dict(coinbasevalue=2100000000000001),dict(coinbasevalue=2**64),
                         dict(longpollid='X'*257),dict(longpollid='x\nline'),
                         dict(curtime=2**32),dict(mintime=2**32),dict(rules=['test']*65),
                         dict(signet_challenge='51'),dict(default_witness_commitment='6a'),
                         dict(vbrequired=2**32),dict(previousblockhash=core.tip),dict(rules=['!unknown'])]:
            core.extra = override
            core.publish()
            check = subprocess.run([binary,'probe','--config',str(path)], env=env, capture_output=True)
            assert check.returncode!=0 and b'unsupported' in check.stderr,(override,check)
        core.extra = {}
        core.publish()
        original = core.payload
        for before, after in [
            (b'"txid":',br'"\u0074xid":"'+b'0'*64+b'","txid":'),
            (b'"data":',br'"d\u0061ta":"00112233445566778899","data":'),
            (b'"data":"',b'"data":"z0'), (b'"data":"',b'"data":"0'),
            (b'"id":1',b'"id":2'), (b'"error":null',b'"error":{"code":-1}'),
            (b'"id":1',br'"id":1,"\u0069d":1'),
            (b'"result":',b'"result":null,"result":'),
        ]:
            core.payload = original.replace(before,after,1)
            assert core.payload!=original
            check = subprocess.run([binary,'probe','--config',str(path)],env=env,capture_output=True,timeout=5)
            assert check.returncode==1 and b'unsupported' in check.stderr, (before,check)
        core.payload = original
        print('PASS malformed RPC and transaction fields, integer bounds, compact targets and mandatory rules')
        old = core.payload
        core.publish()
        good,core.payload = core.payload,old
        core.tip_checks = 0
        with process([binary,'--config',str(path)],root/'transitions.log',env):
            eventually(lambda:core.tip_checks>=2)
            assert unavailable(api) and web(api,'/api/v1/network') is None
            core.payload = good
            eventually(lambda:web(api,'/health/ready'))
            with Miner(listen) as peer:
                first = peer.start()
                assert core.longpolling.wait(3)
                core.required_bits = 0x2000
                core.publish()
                mask = peer.file.readline()
                assert b'mining.set_version_mask' in mask and b'1fffc000' in mask,mask
                protected = peer.job()
                assert int(protected[5],16)&0x2000
                assert peer.request('submit',peer.solve(protected)[0])['error'][0]==20
                core.required_bits = 0
                assert core.longpolling.wait(3)
                core.deferred = good
                core.publish()
                assert core.sent_deferred.wait(3)
                mask = peer.file.readline()
                assert b'mining.set_version_mask' in mask and b'1fffe000' in mask,mask
                newest = peer.job()
                assert newest[1]!=first[1] and newest[1]!=protected[1]
                state = web(api,'/api/v1/network')
                assert state['prevhash']==core.tip and state['generation']==3
                print('PASS stale initial and delayed longpoll templates, version masks and required bits')
                assert core.longpolling.wait(3)
                core.ibd = True
                eventually(lambda:unavailable(api),10)
                core.publish()
                time.sleep(.25)
                assert unavailable(api) and web(api,'/api/v1/network')['generation']==state['generation']
                # Clearing IBD while catching up must not reopen admission.
                core.header_lead = 1
                core.ibd = False
                checks = core.tip_checks
                eventually(lambda:core.tip_checks >= checks+2)
                assert unavailable(api) and web(api,'/api/v1/network')['generation']==state['generation']
                core.header_lead = 0
                eventually(lambda:web(api,'/health/ready'))
                assert peer.job()[-1]
                assert core.longpolling.wait(3)
                core.bad = True
                core.publish()
                eventually(lambda:unavailable(api),10)
                assert web(api,'/api/v1/network')['prevhash']!=core.tip
                core.bad = False
                eventually(lambda:web(api,'/health/ready'))
                assert peer.job()[-1]
                assert web(api,'/api/v1/network')['prevhash']==core.tip
                print('PASS re-entering IBD with an outstanding long poll, header lag, invalid data and recovery')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    args = parser.parse_args()
    for check in [transitions, run]:
        with tempfile.TemporaryDirectory(prefix='pool-faults-') as temp:
            check(args.binary,Path(temp))
