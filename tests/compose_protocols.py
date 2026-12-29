#!/usr/bin/env python3
"""Test the public Compose stack with three mining protocols and a private binary relay."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
from threading import Thread
import subprocess
import sys
import tempfile
import time

from fees import fill
from miner import Miner, base58
from regtest import Node, check_pool_tag, eventually, ports, web
from sv2_peer import Peer, UNPACK, reference, solution

ROOT = Path(__file__).resolve().parents[1]


def snapshot(port):
    diag = web(port, '/api/v1/diagnostics')
    pool = web(port, '/api/v1/pool')
    return dict(diag, connected=pool['connected'], returned=diag['sessions']['returned'],
                ready=diag['admitting'] and pool['online'] and pool['storage_ok'],
                server=pool['profile']=='server', zero_fee=pool['fee_bps']==0,
                refused=sum(diag['refusals'].values()))


class Echo(BaseRequestHandler):
    def handle(self):
        self.request.settimeout(30)
        while data := self.request.recv(16384):
            self.request.sendall(data)


@contextmanager
def serving(server):
    with server:
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


def echo(conn, data):
    conn.sendall(data[:1])
    time.sleep(0.02)
    conn.sendall(data[1:19])
    time.sleep(0.02)
    conn.sendall(data[19:])
    received_exactly(conn,data)


def received_exactly(conn, data):
    # A socket with a timeout can return a partial read even with MSG_WAITALL.
    received = bytearray()
    while len(received) < len(data):
        chunk = conn.recv(len(data)-len(received))
        if not chunk:
            raise ConnectionError(f'EOF after {len(received)} of {len(data)} bytes')
        received.extend(chunk)
    assert received == data


def test(root, image):
    if not sys.platform.startswith('linux') or not os.getuid():
        raise ValueError('Run as a non-root user inside a disposable Linux test VM')
    if not re.fullmatch(r'public-pool:[A-Za-z0-9._-]+', image):
        raise ValueError('Pass a local public-pool image tag')
    project = 'protocoltest'+secrets.token_hex(6)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('POSTGRES_', 'PG', 'POOL_', 'COMPOSE_', 'DOCKER_'))}
    node = Node(root, True)
    gateway = json.loads(subprocess.check_output(['docker','network','inspect','bridge'],env=env))[0]['IPAM']['Config'][0]['Gateway']
    node.zmq = f'tcp://{gateway}:{node.zmq_port}'
    stratum, dashboard, legacy, tls, sv2 = ports(5)
    for name in ['tls','sv2']:
        (root/name).mkdir(mode=0o700)
    reference()
    pub = subprocess.check_output(['docker','run','--rm','--network','none','--user',
                f'{os.getuid()}:{os.getgid()}','-v',f'{root}/sv2:/keys',image,
                'sv2-keygen','/keys/authority.key'],env=env,text=True).strip()
    assert (root/'sv2'/'authority.key').stat().st_mode & 0o077 == 0
    cert = root/'tls'/'fullchain.pem'
    key = root/'tls'/'privkey.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',key,
                    '-out',cert,'-days','2','-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost'],
                   check=True,stderr=subprocess.DEVNULL)
    # The service runs as UID 10001 with the fixture's group added.
    (root/'tls').chmod(0o750)
    for f in (cert,key,root/'sv2'/'authority.key'):
        f.chmod(0o640)
    rpc = json.loads(subprocess.check_output([sys.executable,
        ROOT/'.tools/bitcoin-32.1/share/rpcauth/rpcauth.py','--json','regtest_user']))
    if rpc['username'] != 'regtest_user':
        raise RuntimeError('Unexpected RPC credentials')
    dbsecret, admin = secrets.token_hex(24), secrets.token_hex(24)
    settings = root/'test.env'
    options = dict(POOL_PORT=stratum, POOL_WEB_PORT=dashboard, POOL_NETWORK='regtest',
                   POOL_WEB_DIAGNOSTICS='enabled',
                   POOL_TLS_DIRECTORY=root/'tls', POOL_TLS_PORT=tls,
                   POOL_SV2_KEY=root/'sv2'/'authority.key', POOL_SV2_PORT=sv2,
                   POOL_WEB_SV2_ENDPOINT=f'localhost:{sv2}', POOL_STRATUM_WORKERS=2,
                   POOL_STRATUM_START_DIFFICULTY=8192, POOL_STRATUM_MINIMUM_DIFFICULTY=1,
                   POOL_BITCOIN_RPC_URL=f'http://{gateway}:{node.port}', POOL_BITCOIN_ZMQ_HASHBLOCK=node.zmq,
                   POOL_BITCOIN_USER=rpc['username'], POOL_BITCOIN_PASSWORD=rpc['password'],
                   POOL_DB_PASSWORD=dbsecret, POSTGRES_PASSWORD=admin)
    settings.write_text(''.join(f"{k}='{v}'\n" for k,v in options.items()))
    settings.chmod(0o600)
    override = root/'fixture.yaml'
    override.write_text(f'''services:
  pool:
    image: "{image}"
    restart: "no"
    group_add: ["{os.getgid()}"]
    environment:
      POOL_BITCOIN_LONGPOLL: "disabled"
      POOL_STRATUM_BINARY_UPSTREAM: "{gateway}:{legacy}"
      POOL_STRATUM_SUGGESTED_DIFFICULTY: "initial"
      POOL_WEB_STRATUM_ENDPOINT: "solo.example.org:3333"
      POOL_WEB_INSTANCE: "Example pool"
      POOL_WEB_TLS_ENDPOINT: "localhost:{tls}"
''')

    def compose(*args, data=None, check=True, secure=True):
        cmd = ['docker','compose','-p',project,'--env-file',str(settings),
               '-f',str(ROOT/'compose.yaml'),'-f',str(ROOT/'compose.server.yaml')]
        if secure:
            cmd.extend(['-f',str(ROOT/'compose.tls.yaml'),'-f',str(ROOT/'compose.sv2.yaml')])
        cmd.extend(['-f',str(override),*args])
        result = subprocess.run(cmd,env=env,input=data,text=True,capture_output=True,timeout=100)
        if check and result.returncode:
            # Configuration and SQL input contain disposable test secrets.
            raise RuntimeError('Compose failed at '+str(args[0])+': '+result.stderr.replace(admin,'[hidden]').replace(dbsecret,'[hidden]').replace(rpc['password'],'[hidden]')[-450:])
        return result.stdout.strip()
    def sql(query):
        return compose('exec','-T','timescale','psql','-XAtq','-v','ON_ERROR_STOP=1','-U','pool','-d','pool',
                       data=query)
    try:
        basic = json.loads(compose('config','--format','json',secure=False))['services']['pool']
        assert len(basic['ports'])==2 and 'POOL_STRATUM_TLS_LISTEN' not in basic['environment']
        assert 'POOL_STRATUM_SV2_LISTEN' not in basic['environment']
        secure = json.loads(compose('config','--format','json'))['services']['pool']
        assert len(secure['ports'])==4
        assert any(p['target']==sv2 and p['host_ip']=='127.0.0.1' and int(p['published'])==sv2
                   for p in secure['ports'])
        assert any(p['target']==tls and p['host_ip']=='127.0.0.1' and int(p['published'])==tls
                   for p in secure['ports'])
        compose('up','--no-build','-d','timescale')
        project_net = json.loads(subprocess.check_output(['docker','network','inspect',project+'_default'],env=env))
        subnet = project_net[0]['IPAM']['Config'][0]['Subnet']
        args = ['-rpcthreads=1',f'-rpcbind={gateway}', '-rpcbind=127.0.0.1',f'-rpcallowip={subnet}','-rpcallowip=127.0.0.1',
                '-rpcauth='+rpc['rpcauth'], '-rpcwhitelistdefault=0',
                '-rpcwhitelist=regtest_user:getblockchaininfo,getblocktemplate,getblockheader,submitblock']
        with node.start(args), ExitStack() as servers:
            eventually(lambda:node('getblockchaininfo'))
            expected = fill(node,base58(40),64)
            def ready():
                try:
                    return sql("SELECT NOT pg_is_in_recovery() AND inet_server_addr() IS NULL;")=='t' and \
                           'accepting connections' in compose('exec','-T','timescale','pg_isready','-h','127.0.0.1')
                except RuntimeError:
                    return False
            eventually(ready,60)
            assert sql("SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls) "
                       "FROM pg_roles WHERE rolname=current_user;")=='t'
            compose('up','--no-build','-d','pool')
            eventually(lambda:web(dashboard,'/health/admit')['admit'],60)
            initial=web(dashboard,'/api/v1/pool')
            assert initial['sv2_authority']==pub and initial['sv2_endpoint']==f'localhost:{sv2}'
            assert initial['longpoll_enabled'] is False
            node.flags.append('-rpcclienttimeout=4')
            assert not any(c['method']=='getblocktemplate' for c in node('getrpcinfo')['active_commands'])
            assert initial['fee_bps']==0 and initial['network']=='regtest' and initial['storage_ok']
            assert initial['stratum_endpoint']=='solo.example.org:3333' and initial['instance']=='Example pool'
            assert initial['tls_endpoint']==f'localhost:{tls}' and initial['tls_port']==tls
            assert web(dashboard,'/api/v1/diagnostics')['capacity']==100000
            with socket.create_connection(('127.0.0.1',stratum),timeout=10) as binary, \
                    Miner(stratum,base58(987)+'.plain') as miner:
                # Hold the legacy listener down through a refused connect.
                # Preserve a fragmented binary greeting while V1 starts independently.
                greeting = b'{\x00'+secrets.token_bytes(62)
                binary.sendall(greeting[:1])
                time.sleep(.02)
                binary.sendall(greeting[1:])
                eventually(lambda:snapshot(dashboard)['binary_retries']>=1)
                assert snapshot(dashboard)['binary_pending']==1
                job=miner.start('d=0.5')
                more=secrets.token_bytes(128)
                binary.sendall(more)
                servers.enter_context(serving(ThreadingTCPServer((gateway,legacy), Echo)))
                received_exactly(binary,greeting+more)
                echo(binary,secrets.token_bytes(64))
                recovered=snapshot(dashboard)
                assert recovered['binary_pending']==0 and recovered['binary_recovered']==1
                assert miner.difficulty==1 and job[4]
                eventually(lambda:snapshot(dashboard)['connected']==1)
                sampled=snapshot(dashboard)
                assert sampled['return_available'] and sampled['ready'] and sampled['active']==2 and sampled['binary_active']==1
                assert sampled['capacity']==100000 and sampled['server'] and sampled['zero_fee']
                eventually(lambda:web(dashboard,'/api/v1/diagnostics')['first_shares']['waiting']==1)
                assert sampled['binary_failures']==sampled['refused']==0
                proof, digest=miner.solve(job)
                assert miner.request('submit',proof)['result']
                assert miner.job()[-1] and node('getbestblockhash')==digest
                block=node('getblock',digest,2)
                check_pool_tag(block)
                assert len(block['tx'])==65
                out=block['tx'][0]['vout'][0]
                assert out['scriptPubKey']['address']==base58(987)
                assert round(out['value']*1e8)==expected['coinbasevalue']
                eventually(lambda:sql("SELECT encode(hash,'hex') FROM pp_shares;")==digest)
                eventually(lambda:sql("SELECT hash FROM pp_blocks;")==digest)
                end=web(dashboard,'/api/v1/pool')
                assert end['connected']==end['accepted']==1
                assert end['missed_shares']==end['dispatch_errors']==end['missed_events']==0
                # A plaintext-only return must not affect TLS, SV2 or the relay.
                encrypted = servers.enter_context(Miner(tls,base58(989)+'.secure',str(cert)))
                tls_job = encrypted.start()
                assert tls_job[-1] and encrypted.difficulty == 8192
                native = servers.enter_context(Peer(sv2,pub))
                native.negotiate(4)
                sv2_job = native.start(base58(990)+'.proxy',1,True)
                eventually(lambda:snapshot(dashboard)['connected']==3)
                cid = compose('ps','-q','pool')
                subprocess.run(['docker','kill','--signal=USR1',cid],env=env,check=True,capture_output=True)
                eventually(lambda:snapshot(dashboard)['returned']==1)
                assert miner.file.readline()==b''
                echo(binary, secrets.token_bytes(32768))
                eventually(lambda:snapshot(dashboard)['connected']==2 and not snapshot(dashboard)['returning'])
                final = snapshot(dashboard)
                assert final['ready'] and not final['return_available'] and not final['returning']
                assert final['binary_active']==1 and final['active']==3 and final['binary_failures']==0
                proof2, digest2 = encrypted.solve(tls_job)
                assert encrypted.request('submit',proof2)['result']
                assert encrypted.job()[-1] and node('getbestblockhash')==digest2
                secure_block=node('getblock',digest2,2)
                check_pool_tag(secure_block)
                assert secure_block['tx'][0]['vout'][0]['scriptPubKey']['address']==base58(989)
                eventually(lambda:sql("SELECT encode(s.hash,'hex') FROM pp_shares s "
                                      "JOIN pp_sessions m ON s.session_id=m.id WHERE m.tls;")==digest2)
                job3 = native.next_tip(sv2_job)
                assert job3['parent']==bytes.fromhex(digest2)[::-1]
                proof3,digest3 = solution(job3,1)
                native.send(0x1b,proof3)
                assert UNPACK('<IIIQ',native.receive(0x1c)[1])==(job3['channel'],1,1,8192)
                assert encrypted.job()[-1] and node('getbestblockhash')==digest3
                assert native.next_tip(job3)['parent']==bytes.fromhex(digest3)[::-1]
                block3 = node('getblock',digest3,2)
                check_pool_tag(block3)
                assert block3['tx'][0]['vout'][0]['scriptPubKey']['address']==base58(990)
                eventually(lambda:sql("SELECT encode(s.hash,'hex') FROM pp_shares s "
                                      "JOIN pp_sessions m ON s.session_id=m.id WHERE m.session LIKE 'sv2e-%';")==digest3)
                with Miner(stratum,base58(988)+'.reconnect') as new_miner:
                    assert new_miner.start()[-1] and new_miner.difficulty == 8192
                    tip = node('generatetoaddress',1,base58(40))[0]
                    assert new_miner.job()[-1]
                    published = web(dashboard,'/api/v1/network')
                    assert published['prevhash']==tip and published['source'] in ('zmq','tip')
                    echo(binary,secrets.token_bytes(128))
                    assert snapshot(dashboard)['returned']==1
            eventually(lambda:snapshot(dashboard)['binary_active']==0)
            servers.close()
            # If the old service never returns, release the held client and slot.
            previous = snapshot(dashboard)
            with socket.create_connection(('127.0.0.1',stratum),timeout=27) as held:
                began=time.monotonic()
                held.sendall(b'\x00'*64)
                eventually(lambda:snapshot(dashboard)['binary_pending']==1)
                assert held.recv(1)==b''
                assert 19 <= time.monotonic()-began < 26
            eventually(lambda:snapshot(dashboard)['binary_active']==0)
            expired = snapshot(dashboard)
            assert expired['binary_pending']==0 and expired['binary_failures']==previous['binary_failures']+1
            assert 1 <= expired['binary_retries']-previous['binary_retries'] <= 21
            print('PASS direct Docker, one Core RPC worker, bounded binary retries and timeout, plaintext return, '
                  'verified TLS, native SV2 and relay continuity, new V1 connection, ZMQ, tagged blocks and TimescaleDB shares')
    except BaseException:
        # Avoid logging database output, generated passwords or environment files.
        for line in compose('logs','--tail','10','pool',check=False).splitlines():
            print(line.replace(rpc['password'],'[hidden]').replace(admin,'[hidden]').replace(dbsecret,'[hidden]'))
        raise
    finally:
        compose('down','-v','--remove-orphans')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',required=True)
    with tempfile.TemporaryDirectory(prefix='pp-protocols-') as tmp:
        test(Path(tmp),parser.parse_args().image)
