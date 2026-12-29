#!/usr/bin/env python3
"""Exercise the two Compose profiles with a private Linux Docker Engine and Core."""
from pathlib import Path
import json
import os
import secrets
import subprocess
import tempfile

from miner import Miner, base58
from regtest import Node, eventually, ports, web

ROOT = Path(__file__).resolve().parents[1]


def run(root, server):
    project = 'pptest'+secrets.token_hex(5)
    node = Node(root)
    ipc = root/'ipc'
    socket = ipc/'node.sock'
    listen, api, secure = ports(3)
    db_admin, db_pool = secrets.token_hex(24), secrets.token_hex(24)
    settings = root/'.env'
    command = ['docker','compose','--project-name',project,'--env-file',str(settings),'-f','compose.yaml']
    if server:
        command.extend(['-f','compose.server.yaml'])
        command.extend(['-f','compose.tls.yaml'])
        ipc.mkdir(mode=0o750)
        ipc.chmod(0o750)
        group = root/'socket-group.yaml'
        group.write_text(f'services:\n  pool:\n    group_add: ["{os.getgid()}"]\n')
        command.extend(['-f','compose.ipc.yaml','-f',str(group)])
        tls = root/'tls'
        tls.mkdir(mode=0o755)
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes',
                        '-keyout',str(tls/'privkey.pem'),'-out',str(tls/'fullchain.pem'),
                        '-days','1','-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost'],
                       check=True,stderr=subprocess.DEVNULL)
        # Isolated test files inside a private temporary directory.
        tls.chmod(0o755)
        for f in tls.iterdir():
            f.chmod(0o444)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('COMPOSE_','POOL_','POSTGRES_'))}

    def compose(*args, check=True):
        result = subprocess.run([*command,*args], cwd=ROOT, env=env, check=check, text=True, stdout=subprocess.PIPE)
        return result.stdout.strip()

    def sql(query):
        return compose('exec','-T','timescale','psql','-U','pool','-d','pool','-XAtc',query)

    def configure(user, password):
        values = dict(POOL_PORT=listen, POOL_WEB_PORT=api, POOL_NETWORK='regtest',
                      POOL_WEB_METRICS='enabled', POOL_WEB_DIAGNOSTICS='enabled', POOL_STRATUM_WORKERS=2,
                      POOL_TLS_DIRECTORY=root/'tls', POOL_TLS_PORT=secure,
                      POOL_IPC_DIRECTORY=ipc,
                      POOL_BITCOIN_RPC_URL=f'http://host.docker.internal:{node.port}',
                      POOL_BITCOIN_USER=user, POOL_BITCOIN_PASSWORD=password,
                      POSTGRES_PASSWORD=db_admin, POOL_DB_PASSWORD=db_pool)
        settings.write_text(''.join(f"{k}='{v}'\n" for k,v in values.items()))
        settings.chmod(0o600)

    configure('unused','unused')
    password = 'unused'
    try:
        compose('config','-q')
        compose('create','--no-build')
        def bridge(name):
            return json.loads(subprocess.check_output(['docker','network','inspect',name]))[0]['IPAM']['Config'][0]
        host = bridge('bridge')['Gateway']
        subnet = bridge(project+'_default')['Subnet']
        with node.start([f'-rpcbind={host}','-rpcbind=127.0.0.1',f'-rpcallowip={subnet}','-rpcallowip=127.0.0.1'],
                        ipc=socket if server else None):
            eventually(lambda:node('getblockchaininfo'))
            if server:
                eventually(socket.is_socket)
                socket.chmod(0o660)
            node('generatetoaddress',1,base58(3))
            user,password = node.cookie.read_text().strip().split(':',1)
            configure(user,password)
            compose('up','--no-build','-d')
            eventually(lambda:web(api,'/health/ready')['ready'],40)
            eventually(lambda:web(api,'/api/v1/pool')['storage_ok'],60)
            view = web(api,'/api/v1/pool')
            assert view['profile']==('server' if server else 'standalone') and view['network']=='regtest'
            assert view['stratum_port']==listen
            assert view['tls_port']==(secure if server else 0)
            assert view['ipc_enabled']==server
            assert len(web(api,'/api/v1/diagnostics')['connections'])==2
            assert 'public_pool_ready 1' in web(api,'/metrics')
            if server:
                eventually(lambda:web(api,'/api/v1/pool')['ipc_online'])
                assert sql("SELECT rolsuper FROM pg_roles WHERE rolname=current_user")=='f'
                assert sql('SELECT count(*) FROM timescaledb_information.continuous_aggregates')=='4'
                compose('stop','timescale')
                eventually(lambda:not web(api,'/api/v1/pool')['storage_ok'],20)
            with Miner(secure if server else listen,base58(10)+'.docker',
                       tls/'fullchain.pem' if server else None) as miner:
                job = miner.start()
                proof,digest = miner.solve(job)
                assert miner.request('submit',proof)['result']
                assert miner.job()[-1]
                assert node('getbestblockhash')==digest
                if server:
                    eventually(lambda:web(api,'/api/v1/pool')['ipc_notifications']==1)
                eventually(lambda:any(b['hash']==digest for b in web(api,'/api/v1/blocks')))
            compose('restart','pool')
            eventually(lambda:web(api,'/health/ready')['ready'],30)
            if server:
                eventually(lambda:web(api,'/api/v1/pool')['ipc_online'])
                compose('start','timescale')
                eventually(lambda:web(api,'/api/v1/pool')['storage_ok'],45)
                eventually(lambda:sql('SELECT count(*) FROM pp_shares')=='1')
                assert sql("SELECT encode(hash,'hex') FROM pp_shares")==digest
                assert sql("SELECT hash FROM pp_blocks")==digest
            eventually(lambda:any(b['hash']==digest for b in web(api,'/api/v1/blocks')))
            assert web(api,'/api/v1/pool')['missed_events']==0
            print('PASS',view['profile'],'Compose block, restart and persisted history',
                  'with IPC, TLS, database outage and non-superuser replay' if server else '',flush=True)
    except BaseException:
        output = compose('logs','--tail','20',check=False)
        for secret in [password, db_admin, db_pool]:
            output = output.replace(secret,'[redacted]')
        print(output)
        raise
    finally:
        # Only the two unique projects created in this test have their volumes removed.
        compose('down','-v','--remove-orphans')


if __name__ == '__main__':
    for profile in (False, True):
        with tempfile.TemporaryDirectory(prefix='pp-compose-') as tmp:
            run(Path(tmp),profile)
