#!/usr/bin/env python3
"""Native SV2 Mining Protocol with SRI codecs and a fresh, disconnected Bitcoin Core."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

from fees import fill
from miner import Miner, base58, sha256d
from regtest import Node, check_pool_tag, eventually, ports, process, web
from sv2_peer import D1, PACK, UNPACK, Peer, opening, reference, setup, solution, string


def base58check(value):
    data = value + sha256d(value)[:4]
    n = int.from_bytes(data,'big')
    text = ''
    while n:
        n,digit = divmod(n,58)
        text = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'[digit]+text
    return '1'*(len(data)-len(data.lstrip(b'\0')))+text


def key_checks(binary,root,env):
    key = root/'authority.key'
    def call(command,file,success=True):
        result = subprocess.run([binary,command,file],env=env,capture_output=True,timeout=5)
        assert (result.returncode==0)==success
        assert result.returncode in (0,2)
        if success:
            assert not result.stderr
            return result.stdout.decode().strip()
        assert not result.stdout
    public = call('sv2-keygen',key)
    assert key.stat().st_mode & 0o077 == 0
    original = key.read_bytes()
    assert len(original.strip())==64 and call('sv2-pubkey',key)==public
    call('sv2-keygen',key,False)
    assert original==key.read_bytes()
    key.chmod(0o644)
    call('sv2-pubkey',key,False)
    key.chmod(0o600)
    sample = root/'sri.key'
    sample.touch(mode=0o600)
    sample.write_text(base58check(bytes.fromhex(original.decode().strip())))
    assert call('sv2-pubkey',sample)==public
    for value in ['00'*32,'gg'*32,'text','ff'*128]:
        sample.write_text(value)
        call('sv2-pubkey',sample,False)
    sample.unlink()
    sample.symlink_to(key)
    call('sv2-pubkey',sample,False)
    assert call('sv2-pubkey',key)==public
    other = call('sv2-keygen',root/'other.key')
    assert public!=other
    print('PASS private key generation, no overwrite, persistent public identity, SRI and legacy formats')
    return key,public,other


def expect_disconnect(conn):
    conn.settimeout(3)
    try:
        assert conn.recv(1)==b''
    except ConnectionResetError:
        pass


def rejected(peer, kind, code, identity, sequence=None):
    _,reply = peer.receive(kind)
    header = PACK('<I',identity)
    if sequence is not None:
        header += PACK('<I',sequence)
    assert reply==header+string(code),(kind,code,reply)


def handshake_checks(port,pub,other):
    try:
        with Peer(port,other):
            raise AssertionError('wrong authority accepted')
    except ValueError:
        pass
    for protocol,flags,versions,code,bad in [
        (1,0,(2,2),'unsupported-protocol',0),
        (2,0,(2,2),'unsupported-protocol',0),
        (0,1,(3,4),'protocol-version-mismatch',0),
        (0,1,(1,1),'protocol-version-mismatch',0),
        (0,0x80000007,(2,2),'unsupported-feature-flags',0x80000002),
        (0,2,(2,2),'unsupported-feature-flags',2),
    ]:
        with Peer(port,pub) as p:
            p.send(0,setup(flags,protocol,versions),raw=protocol!=0)
            rejected(p,2,code,bad)
            expect_disconnect(p.conn)
    with Peer(port,pub) as p:
        p.send(0,setup(vendor=b'invalid\x00agent'),raw=True)
        rejected(p,2,'invalid-setup',0)
        expect_disconnect(p.conn)
    with Peer(port,pub) as p:
        p.send(0x10,opening(base58(4),1))
        expect_disconnect(p.conn)
    for condition in ['header','body','oversize','channel','duplicate']:
        with Peer(port,pub) as p:
            p.negotiate()
            if condition=='duplicate':
                p.send(0,setup())
            elif condition=='channel':
                p.send(0x10,opening(base58(5),1),raw=True,extension=0x8000)
            elif condition=='oversize':
                p.write(p.frame(0x10,bytes(4097),raw=True)[:22])
            else:
                wire=bytearray(p.frame(0x10,opening(base58(5),1)))
                wire[0 if condition=='header' else -1] ^= 1
                p.write(wire)
            expect_disconnect(p.conn)
    with Peer(port,pub) as p:
        p.negotiate(1)
        p.send(0x13,opening(base58(6),1,True))
        rejected(p,0x12,'standard-jobs-required',1)
        p.send(0x0a,bytes(8),raw=True,extension=0x7fff)
        assert p.start(base58(6)+'.standard',2)['target']>0
    print('PASS SRI server authentication, flags, version, framing, channel bit and bounded input checks')


def open_checks(peer):
    for request,login,extra,rate,target,code in [
        (1,base58(7,0),8,0.,D1,'unknown-user'),
        (2,base58(7)+'.a.b',8,0.,D1,'unknown-user'),
        (3,base58(7)+'.'+'a'*65,8,0.,D1,'unknown-user'),
        (4,base58(7),9,0.,D1,'min-extranonce-size-too-large'),
        (5,base58(7),8,0.,0,'max-target-out-of-range'),
        (6,base58(7),8,-1.,D1,'invalid-nominal-hashrate'),
        (7,base58(7),8,float('nan'),D1,'invalid-nominal-hashrate'),
        (8,base58(7),8,float('inf'),D1,'invalid-nominal-hashrate'),
    ]:
        peer.send(0x13,opening(login,request,True,rate,target,extra),raw=True)
        rejected(peer,0x12,code,request)


def submit_checks(peer,job):
    channel = job['channel']
    proof,_ = solution(job,55,valid=False)
    for kind,body,code in [
        (0x1b,proof,'difficulty-too-low'),
        (0x1a,proof[:24],'invalid-share'),
        (0x1b,proof[:24]+string(b'1234567'),'bad-extranonce-size'),
        (0x1b,proof[:24]+string(b'123456789'),'bad-extranonce-size'),
        (0x1b,proof[:8]+bytes(4)+proof[12:],'invalid-job-id'),
        (0x1b,proof[:16]+PACK('<I',job['time']-1)+proof[20:],'invalid-share'),
        (0x1b,proof[:16]+PACK('<I',0xffffffff)+proof[20:],'invalid-share'),
        (0x1b,proof[:20]+PACK('<I',job['version']^1)+proof[24:],'version-rolling-not-allowed'),
    ]:
        peer.send(kind,body)
        rejected(peer,0x1d,code,channel,55)
    peer.send(0x1b,PACK('<I',999)+proof[4:])
    rejected(peer,0x1d,'invalid-channel-id',999,55)
    for cid,rate,target,code in [(999,0.,D1,'invalid-channel-id'),(channel,-1.,D1,'invalid-nominal-hashrate'),
                                  (channel,0.,0,'max-target-out-of-range')]:
        peer.send(0x16,PACK('<If',cid,rate)+target.to_bytes(32,'little'),raw=True)
        rejected(peer,0x17,code,cid)
    return proof


def check_payout(node,digest,receiver,operator,expected):
    eventually(lambda:node('getbestblockhash')==digest,8)
    block = node('getblock',digest,2)
    check_pool_tag(block)
    if expected:
        assert [t['txid'] for t in block['tx'][1:]]==[t['txid'] for t in expected['transactions']]
    coinbase = block['tx'][0]
    assert coinbase['vin'][0]['txinwitness']==['00'*32]
    outputs = coinbase['vout']
    assert outputs[-1]['scriptPubKey']['hex'].startswith('6a24aa21a9ed')
    assert [t['scriptPubKey']['address'] for t in outputs[:-1]]==([receiver,operator] if operator else [receiver])
    total = expected['coinbasevalue'] if expected else 5000000000
    fee = total*125//10000
    assert [round(t['value']*100000000) for t in outputs[:-1]]==([total-fee,fee] if operator else [total])


def exercise(binary,root,node,key,pub,other,env,template,server):
    v1,sv2,api=ports(3)
    recv1,recv2,operator = base58(4501),node('decodescript','51')['segwit']['address'],base58(4503)
    path = root/'sv2.toml'
    path.write_text(f'''network="regtest"
profile="{'server' if server else 'standalone'}"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
zmq_hashblock="{node.zmq}"
[stratum]
listen="127.0.0.1:{v1}"
sv2_listen="127.0.0.1:{sv2}"
sv2_authority_key={json.dumps(str(key))}
sv2_max_channels=2
start_difficulty=8192
minimum_difficulty=1
workers=2
[operator]
fee_basis_points=125
address="{operator}"
[storage]
path={json.dumps(str(root/'pool.db'))}
raw_days=1
[web]
listen="127.0.0.1:{api}"
sv2_endpoint="solo.example.org:34254"
''')
    pool = lambda:web(api,'/api/v1/pool')
    diagnostics = lambda:web(api,'/api/v1/diagnostics')
    cmd = [binary,'--config',str(path)]
    subprocess.run([binary,'check-config',*cmd[1:]],env=env,check=True)
    with process(cmd,root/'sv2.log',env):
        eventually(lambda:web(api,'/health/ready')['ready'])
        view=pool()
        assert view['sv2_port']==sv2 and view['sv2_endpoint']=='solo.example.org:34254' and view['sv2_authority']==pub
        assert key.name not in json.dumps(view) and key.read_text().strip() not in json.dumps(view)
        handshake_checks(sv2,pub,other)
        eventually(lambda:diagnostics()['sv2']['sockets']==0 and pool()['connected']==0)
        with Peer(sv2,pub,fragment=True) as p, Miner(v1,recv1+'.v1') as legacy:
            legacy.start()
            p.negotiate(4)
            open_checks(p)
            std = p.start(recv1+'.direct',20)
            ext = p.start(recv2+'.proxy',21,True,minimum=6,rate=2**32)
            assert std['target']==D1//8192 and ext['target']==D1//30
            assert std['channel']!=ext['channel'] and std['group']!=ext['group']
            assert len({std['prefix'][:4],ext['prefix'],bytes.fromhex(legacy.extra1)})==3
            eventually(lambda:pool()['connected']==3)
            for addr,protocol in [(recv1,'sv2-standard'),(recv2,'sv2-extended')]:
                rows = web(api,'/api/v1/miners/'+addr+'/workers')
                worker,=[r for r in rows if r['protocol']==protocol]
                assert not worker['tls'] and 'SRI/Test' in worker['agent'] and 'private-device-id' not in str(rows)
            with Peer(sv2,pub) as full:
                full.negotiate()
                full.send(0x10,opening(recv1,30))
                rejected(full,0x12,'channel-limit',30)
            late = submit_checks(p,ext)
            # A tighter cap applies to the following job. The previous active
            # assignment remains valid, even with a newer revision outstanding.
            p.send(0x16,PACK('<If',std['channel'],0.)+(1).to_bytes(32,'little'))
            cid,cap = UNPACK('<I32s',p.receive(0x21)[1])
            assert cid==std['channel'] and int.from_bytes(cap,'little')==1
            replacement = p.job(False,cid,std)
            assert replacement['root']==std['root']
            proof1,digest1 = solution(std,0xffffffff,roll=0x20)
            # Both frames in the same TCP write exercise ordering and duplicate
            # detection across difficulty revisions on one channel.
            replay = PACK('<III',cid,0,replacement['job'])+proof1[12:]
            p.fragment=False
            p.write(p.frame(0x1a,proof1)+p.frame(0x1a,replay))
            assert UNPACK('<IIIQ',p.receive(0x1c)[1])==(cid,0xffffffff,1,8192)
            rejected(p,0x1d,'duplicate-share',cid,0)
            check_payout(node,digest1,recv1,operator,template)
            std,ext = p.next_tip(replacement),p.next_tip(ext)
            assert std['parent']==ext['parent']==bytes.fromhex(digest1)[::-1]
            assert legacy.job()[-1]
            p.send(0x1b,late)
            rejected(p,0x1d,'stale-share',ext['channel'],55)
            proof2,digest2=solution(ext,56,roll=0x10002000)
            p.send(0x1b,proof2)
            assert UNPACK('<IIIQ',p.receive(0x1c)[1])==(ext['channel'],56,1,30)
            check_payout(node,digest2,recv2,operator,None)
            std,ext = p.next_tip(std),p.next_tip(ext)
            assert std['parent']==ext['parent']==bytes.fromhex(digest2)[::-1]
            assert legacy.job()[-1]
            # The target-one channel must still send a network solution to
            # Core. Its wire summary saturates, with no work invented in storage.
            proof3,digest3=solution(std,1)
            p.send(0x1a,proof3)
            assert UNPACK('<IIIQ',p.receive(0x1c)[1])==(cid,1,1,2**64-1)
            check_payout(node,digest3,recv1,operator,None)
            std,ext = p.next_tip(std),p.next_tip(ext)
            assert legacy.job()[-1]
            def caught_up():
                d=diagnostics()
                s=d['sv2']
                return s if s['accepted']==3 and s['last_sent']==2 and d['sent']==1 else None
            last=eventually(caught_up)
            assert last['standard']==last['extended']==last['sockets']==1
            assert last['stale']==2 and last['rejected']==10 and last['last_us']>0,last
            assert last['rejections']==dict(unknown_job=1,expired_job=0,stale_tip=1,duplicate=1,
                                            low_difficulty=1,invalid=6),last
            invalid=last['invalid_shares']
            assert sum(invalid.values())==6 and invalid['extranonce']==2 and invalid['parameters']==1
            assert invalid['ntime']==2 and invalid['version']==1
            assert sum(diagnostics()['rejections'].values())==0
            metrics=web(api,'/metrics')
            assert 'public_pool_sv2_accepted_total 3\n' in metrics
            assert 'public_pool_sv2_rejections_total{reason="duplicate"} 1\n' in metrics
            assert 'public_pool_sv2_invalid_shares_total{reason="ntime"} 2\n' in metrics
            if not server:
                scores=eventually(lambda:web(api,'/api/v1/high-scores'))
                assert len(scores)==2 and all(row['at'] for row in scores)
                assert recv1 not in str(scores) and recv2 not in str(scores)
            p.send(0x18,PACK('<I',std['group'])+string('done'))
            p.send(0x1a,proof3)
            rejected(p,0x1d,'invalid-channel-id',cid,1)
            rejoin=p.start(recv1+'.again',22)
            assert rejoin['prefix']!=std['prefix'] and rejoin['channel']!=cid
            for ch in [ext,rejoin]:
                p.send(0x18,PACK('<I',ch['channel'])+string(''))
            eventually(lambda:pool()['connected']==1)
            assert legacy.request('extranonce.subscribe',[])['result']
        eventually(lambda:pool()['connected']==0 and diagnostics()['sv2']['sockets']==0)
        state=pool()
        assert state['accepted']==3 and state['stale']==2 and state['rejected']==10
        for name in ('missed_events','missed_shares','missed_block_writes','dispatch_errors'):
            assert state[name]==0
        eventually(lambda:len([v for v in web(api,'/api/v1/blocks') if v['hash'] in (digest1,digest2,digest3)
                               and v['status']=='accepted'])==3)
        print('PASS simultaneous V1 and SV2, independent payouts, fee transactions, duplicate, stale, max target and three blocks')
    for addr,worker,hashes in [(recv1,'direct',[digest1,digest3]),(recv2,'proxy',[digest2])]:
        records=subprocess.check_output([binary,'audit',addr,'--config',path,'--worker',worker,'--show-shares'],
                                         env=env,text=True,timeout=30).splitlines()
        result=[json.loads(row) for row in records]
        assert result[-1]==dict(verified=len(hashes),credited_micro='0'), result[-1]
        # SQLite orders by whole-second timestamp then hash. Multiple
        # regtest blocks can be accepted in the same second.
        assert sorted(row['share']['hash'] for row in result[:-1])==sorted(hashes)
        for row in result[:-1]:
            digest=row['share']['hash']
            assert row['header']==node('getblockheader',digest,'false')
            assert row['share']['miner']['session'].startswith('sv2')
            if digest==digest3:
                assert int(row['assigned_micro'])>2**64*1000000
            else:
                assert row['assigned_micro']==('8192000000' if digest==digest1 else '30000000')
    # A different, fee-bearing template exercises the extended Merkle
    # path. The next regtest halving also changes the subsidy.
    template = fill(node,base58(4504),len(template['transactions']))
    env.update(POOL_OPERATOR_FEE_BASIS_POINTS='0',POOL_OPERATOR_ADDRESS='',POOL_STRATUM_LISTEN='',
               POOL_STRATUM_START_DIFFICULTY='50000000000000000000')
    with process(cmd,root/'restart.log',env):
        eventually(lambda:web(api,'/health/ready')['ready'])
        assert pool()['stratum_port']==0 and pool()['sv2_port']==sv2
        with socket.socket() as check:
            assert check.connect_ex(('127.0.0.1',v1))!=0
        with Peer(sv2,pub) as p:
            p.negotiate()
            job = p.start(recv1+'.after-restart',0,True)
            assert job['parent']==bytes.fromhex(template['previousblockhash'])[::-1] and job['branch']
            assert job['target']==D1//50000000000000000000
            # Return to the same parent. SetNewPrevHash retired the first
            # job, although it references this parent too.
            retired,_=solution(job,11,valid=False)
            fork = node('generateblock',recv1,'[]')['hash']
            job = p.next_tip(job)
            assert job['parent']==bytes.fromhex(fork)[::-1]
            node('invalidateblock',fork)
            job = p.next_tip(job)
            assert job['parent']==bytes.fromhex(template['previousblockhash'])[::-1] and job['branch']
            p.send(0x1b,retired)
            rejected(p,0x1d,'stale-share',job['channel'],11)
            proof,digest=solution(job,12,roll=0x10000020)
            p.send(0x1b,proof)
            p.conn.shutdown(socket.SHUT_WR)
            assert UNPACK('<IIIQ',p.receive(0x1c)[1])==(job['channel'],12,1,2**64-1)
            check_payout(node,digest,recv1,None,template)
        eventually(lambda:any(b['hash']==digest and b['status']=='accepted' for b in web(api,'/api/v1/blocks')))
    records=subprocess.check_output([binary,'audit',recv1,'--config',path,'--worker','after-restart','--show-shares'],
                                     env=env,text=True,timeout=30).splitlines()
    row,summary = map(json.loads,records)
    assert row['header']==node('getblockheader',digest,'false')
    assert row['assigned_micro']=='50000000000000000000000000' and summary==dict(verified=1,credited_micro='0')
    print('PASS extended Merkle path, reorg, half-close, full payout and network solution at 50 exadiff')
    print('PASS stable authority across restart and byte-identical', 'TimescaleDB' if server else 'SQLite', 'audit')


def run(binary,root,server=False,transactions=16):
    reference()
    env={k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    if server:
        env['POOL_STORAGE_POSTGRES']=os.environ['POOL_STORAGE_POSTGRES']
    key,pub,other=key_checks(binary,root,env)
    node=Node(root,True)
    with node.start():
        eventually(lambda:node('getblockchaininfo'))
        template=fill(node,base58(4499),transactions)
        exercise(binary,root,node,key,pub,other,env,template,server)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--server',action='store_true',help='only with the private tests/server.py fixture')
    parser.add_argument('--transactions',type=int,default=16)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-sv2-') as temp:
        run(str(Path(args.binary).resolve()),Path(temp),args.server,args.transactions)
