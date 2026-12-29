#!/usr/bin/env python3
"""Encrypted SV2 ordinary shares and target changes on a private hard-target fixture."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

from core_fixture import Core
from miner import base58, sha256d
from regtest import eventually, ports, process, web
from sv2 import expect_disconnect, rejected
from sv2_peer import D1, PACK, UNPACK, Peer, opening, reference, setup, solution, string


def accept(p,job,seq,roll,hashes,units):
    proof,digest=solution(job,seq,roll=roll,share=True)
    p.send(0x1b if job['extended'] else 0x1a,proof)
    assert UNPACK('<IIIQ',p.receive(0x1c)[1])==(job['channel'],seq,1,0)
    assert digest not in hashes
    hashes[digest]=str(units)
    return proof


def difficulty(p,old,units):
    cid,target=UNPACK('<I32s',p.receive(0x21)[1])
    assert cid==old['channel']
    target=int.from_bytes(target,'little')
    assert target==D1*1000000//units
    job=p.job(old['extended'],cid,old)
    return dict(job,target=target)


def channels(port,public,address):
    with Peer(port,public) as p:
        p.negotiate()
        jobs=[p.start(address+'.capacity',i,bool(i%2)) for i in range(32)]
        assert len(set(job['prefix'][:4] for job in jobs))==len(jobs)
        p.send(0x10,opening(address,32))
        rejected(p,0x12,'channel-limit',32)
        p.send(0x18,PACK('<I',jobs[12]['channel'])+string(''))
        assert p.start(address,33)['channel']>jobs[-1]['channel']


def fixed_versions(core,port,public,address,hashes):
    with Peer(port,public) as waiting, Peer(port,public) as rolling:
        waiting.negotiate()
        rolling.negotiate(4)
        rolling.start(address,0,True)
        core.required_bits=0x20
        core.publish()
        expect_disconnect(rolling.conn)
        waiting.send(0x10,opening(address,2))
        rejected(waiting,0x12,'version-rolling-unavailable',2)
    with Peer(port,public) as p:
        p.send(0,setup(4))
        rejected(p,2,'unsupported-feature-flags',4)
    with Peer(port,public) as p:
        p.negotiate(fixed=True)
        job=p.start(address+'.fixed',3,True)
        assert job['version'] & 0x20
        body,_=solution(job,2,roll=0x20,share=True,valid=False)
        p.send(0x1b,body)
        rejected(p,0x1d,'version-rolling-not-allowed',job['channel'],2)
        accept(p,job,3,0,hashes,4)


def run(binary,root,server=False):
    reference()
    address=base58(secrets.randbits(160))
    env={k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    if server:
        env.update(POOL_STORAGE_POSTGRES=os.environ['POOL_STORAGE_POSTGRES'],POOL_PROFILE='server')
    v1,port,api=ports(3)
    key=root/'authority.key'
    pub=subprocess.check_output([binary,'sv2-keygen',key],text=True,env=env).strip()
    env.update(POOL_STORAGE_RAW_DAYS='1',POOL_STRATUM_WORKERS='1',POOL_STRATUM_TARGET_SHARE_SECONDS='1',
               POOL_STRATUM_MINIMUM_DIFFICULTY='0.000001',POOL_STRATUM_START_DIFFICULTY='0.000004',
               POOL_STRATUM_SV2_LISTEN=f'127.0.0.1:{port}',POOL_STRATUM_SV2_AUTHORITY_KEY=str(key))
    core=Core(5)
    core.extra=dict(bits='1d00ffff',target=f'{D1:064x}')
    core.publish()
    hashes={}
    pool=lambda:web(api,'/api/v1/pool')
    with core.run():
        path=core.config(root,v1,api)
        with process([binary,'--config',path],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready')['ready'])
            channels(port,pub,address)
            eventually(lambda:pool()['connected']==0)
            with Peer(port,pub) as p:
                p.negotiate()
                old=p.start(address+'.automatic',1,True)
                eventually(lambda:pool()['connected']==1)
                assert pool()['active_workers']==0
                assert old['target']==D1*250000
                new=difficulty(p,old,1)
                # The earlier assignment keeps its credit and its header
                # cannot be resubmitted against the new, easier target.
                proof=accept(p,old,5,0x20,hashes,4)
                eventually(lambda:pool()['active_workers']==1)
                replay=PACK('<III',new['channel'],6,new['job'])+proof[12:]
                p.send(0x1b,replay)
                rejected(p,0x1d,'duplicate-share',new['channel'],6)
                accept(p,new,7,0x40,hashes,1)
                # The immediately active job after a same-parent refresh
                # must retain the activation timestamp and the target.
                core.extra.update(coinbasevalue=5000000999)
                core.publish(same_tip=True)
                refresh=p.job(True,new['channel'],new)
                assert refresh['parent']==new['parent']
                accept(p,refresh,8,0x60,hashes,1)
                # An adjacent max_target requires rounding toward harder work.
                bound=(D1*250000-1).to_bytes(32,'little')
                p.send(0x16,PACK('<If',new['channel'],0.)+bound)
                final=difficulty(p,refresh,5)
                accept(p,final,9,0x80,hashes,5)
            with Peer(port,pub) as p:
                p.negotiate(1)
                small=p.start(address+'.standard',2)
                accept(p,small,42,0x10000000,hashes,4)
                eventually(lambda: any(w['active'] and w['protocol']=='sv2-standard'
                                      for w in web(api,'/api/v1/miners/'+address)['workers']))
            fixed_versions(core,port,pub,address,hashes)
            eventually(lambda:pool()['connected']==0 and pool()['accepted']==len(hashes))
            state=pool()
            assert state['active_workers']==0
            assert state['stale']==0 and state['rejected']==2 and state['missed_events']==0
            assert state['missed_shares']==0 and not core.submissions
    cmd=[binary,'audit',address,'--config',path,'--show-shares']
    rows=list(map(json.loads,subprocess.check_output(cmd,env=env,text=True,timeout=30).splitlines()))
    assert rows.pop()==dict(verified=len(hashes),credited_micro=str(sum(map(int,hashes.values()))))
    for row in rows:
        digest=sha256d(bytes.fromhex(row['header']))[::-1].hex()
        assert not row['share']['candidate'] and digest==row['share']['hash']
        assert row['assigned_micro']==row['credited_micro']==hashes.pop(digest)
    assert not hashes
    print('PASS SV2 channel reuse, rolling negotiation, vardiff, same-tip refresh, late credit and ordinary share audit')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--server',action='store_true',help='only with tests/server.py private fixture')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-sv2-shares-') as temp:
        run(str(Path(args.binary).resolve()),Path(temp),args.server)
