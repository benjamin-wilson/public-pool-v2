#!/usr/bin/env python3
"""Check a native archive, Linux image, or optional 64-bit Wine runner on private regtest."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile

from miner import Miner, base58
from regtest import Node, eventually, ports, process, web


def image_target(args):
    # An extracted archive can also run inside its matching Linux userland
    # under binfmt when the workstation has another CPU architecture.
    mount = []
    if args.binary:
        executable = Path(args.binary).resolve()
        assert executable.name=='public-pool' and (executable.parent/'libpool-tip.so').is_file()
        mount = ['-v',f'{executable.parent}:/opt/release:ro','--entrypoint','/opt/release/public-pool']
    return ['--platform',args.platform,*mount,args.image]


@contextmanager
def launch(args, root, config):
    path = root / 'pool.toml'
    path.write_text(config)
    log = root / 'portable.log'
    if not (args.image or args.wine):
        env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
        with process([args.binary,'run','--config',str(path)],log,env) as proc:
            yield proc
        return

    name = 'pp-check-'+os.urandom(5).hex()
    cmd = ['docker','run','--rm','--name',name,'--network','host']
    if args.wine:
        # A locally built, disposable Ubuntu wine64 image running as the current UID.
        for file in ['public-pool.exe','libzmq.dll']:
            shutil.copy2(Path(args.binary).parent/file,root)
        cmd += ['--platform','linux/amd64','-v',f'{root}:/home/ubuntu',
                '-e','WINEPREFIX=/home/ubuntu/.wine',args.wine,'public-pool.exe','run','--config','pool.toml']
    else:
        # Docker's defaults bind all interfaces. Keep this test on loopback.
        cmd += ['-v',f'{path}:/etc/public-pool/pool.toml:ro',
                '--read-only','--tmpfs','/data:uid=10001,gid=10001',
                '-e','POOL_WEB_LISTEN='+args.web, '-e','POOL_STRATUM_LISTEN='+args.listen,
                *image_target(args)]
        if args.binary:
            cmd += ['run','--config','/etc/public-pool/pool.toml']
    with log.open('w') as output:
        proc = subprocess.Popen(cmd,stdout=output,stderr=subprocess.STDOUT)
        try:
            yield proc
        except BaseException:
            print(log.read_text()[-2500:])
            raise
        finally:
            if proc.poll() is None:
                subprocess.run(['docker','stop','--time','12',name],check=False,stdout=subprocess.DEVNULL)
            proc.wait(timeout=20)
            if proc.returncode and not args.wine:
                raise AssertionError(log.read_text()[-2500:])


def run(args, root):
    if args.image:
        subprocess.run(['docker','run','--rm','--network','none',
                        '-e','POOL_BITCOIN_IPC_SOCKET=/run/offline.sock',*image_target(args),
                        'check-config','--config','/etc/public-pool/pool.toml'], check=True)
    if args.image and Path('/sys/fs/cgroup/cgroup.controllers').is_file():
        output = subprocess.check_output([
            'docker','run','--rm','--network','none',
            '--cpus=1','-e','POOL_STORAGE_POSTGRES=dbname=pool',*image_target(args),
            'check-config','--config','/etc/public-pool/pool.toml','--profile','server',
        ], text=True)
        assert 'workers=1 ' in output, output
    node = Node(root,True)
    with node.start():
        eventually(lambda:node('getblockchaininfo'))
        node('generatetoaddress',1,base58(2))
        user, password = node.cookie.read_text().strip().split(':',1)
        payout = node('decodescript','51')['segwit']['address']
        listen, api = ports(2)
        args.web, args.listen = f'127.0.0.1:{api}', f'127.0.0.1:{listen}'
        work = root/'bundle'
        work.mkdir()
        path = str(work/'stats.db') if not args.wine and not args.image else 'stats.db'
        config = f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
user={json.dumps(user)}
password={json.dumps(password)}
zmq_hashblock="{node.zmq}"
[stratum]
listen="{args.listen}"
max_connections=1
[web]
listen="{args.web}"
[storage]
path={json.dumps(path)}
'''
        with launch(args,work,config) as pool:
            def ready():
                assert pool.poll() is None, (work/'portable.log').read_text()[-1500:]
                return web(api,'/health/ready').get('ready')
            eventually(ready,60)
            assert web(api,'/health/live')['live']
            overview = web(api,'/')
            assert 'Public Pool' in overview and 'High scores' in overview and 'href="/terms"' in overview
            assert 'public_pool@strike.me' in overview and 'bc1q99n3pu025yyu0jlywpmwzalyhm36tg5u37w20d' in overview
            terms = web(api,'/terms')
            assert 'Effective June 20, 2026' in terms and terms.count('<section>')==9
            source = 'https://github.com/benjamin-wilson/public-pool-v2'
            assert f'href="{source}"' in terms and f'href="{source}"' in overview
            assert web(api,'/terms.html')==terms
            assert '<svg' in web(api,'/qr-code-ln.svg') and '<svg' in web(api,'/qr-code-onchain.svg')
            eventually(lambda:web(api,'/api/v1/high-scores')==[])
            assert 'drawArraysInstanced' in web(api,'/particles.js')
            assert web(api,'/api/v1/pool')['fee_bps'] == 0
            with Miner(listen,payout+'.unit') as miner:
                miner.start('d=50000000000000000000.000001')
                workers = '/api/v1/miners/'+payout+'/workers'
                eventually(lambda:any(w['difficulty_micro']==str(50*10**24+1) for w in web(api,workers)))
                maximum = 65535 << 208
                assert miner.request('suggest_difficulty',[maximum])['result']
                job = miner.job()
                assert miner.difficulty == maximum
                with socket.create_connection(('127.0.0.1',listen),timeout=3) as overflow:
                    assert not overflow.recv(10)
                proof, digest = miner.solve(job)
                assert miner.request('submit',proof)['result']
                assert miner.job()[-1]
                block = node('getblock',digest,2)
                outputs = block['tx'][0]['vout']
                assert len(outputs)==2 and outputs[0]['scriptPubKey']['address']==payout
                assert outputs[0]['value']==50 and outputs[1]['value']==0
                assert outputs[1]['scriptPubKey']['hex'].startswith('6a24aa21a9ed')
                eventually(lambda:any(b['hash']==digest for b in web(api,'/api/v1/blocks')))
                poolview = web(api,'/api/v1/pool')
                assert poolview['accepted']==1 and poolview['connected']==1
                assert poolview['missed_events']==0 and poolview['storage_ok']
                assert poolview['hashrate']==0 and not poolview['dispatch_errors'] and not poolview['missed_block_writes']
                scores=eventually(lambda:web(api,'/api/v1/high-scores'))
                assert len(scores)==1 and scores[0]['rank']==1 and scores[0]['device']=='Bitaxe'
                assert scores[0]['difficulty_micro']==str(maximum*10**6//int(digest,16))
                assert payout not in str(scores) and digest not in str(scores)
                assert web(api,workers)[0]['difficulty_micro']==str(maximum*10**6)
                assert web(api,'/api/v1/network')['prevhash']==digest
                assert web(api,'/api/v1/diagnostics')['sent']==1
                print('PASS standalone binary, dashboard, connection limit, 50 exadiff, target-one P2WSH block and SQLite')
        if not args.image and not args.wine:
            import sqlite3
            # A sqlite3 connection context ends a transaction but keeps the
            # file open. Windows needs the handle closed before temp cleanup.
            with closing(sqlite3.connect(path)) as db:
                assert db.execute('SELECT COUNT(*) FROM accepted').fetchone()[0]==0
                assert db.execute('SELECT COUNT(*) FROM blocks').fetchone()[0]==1
                assert db.execute('SELECT COUNT(*) FROM records').fetchone()[0]==1


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',help='native executable or an extracted archive binary with --image')
    parser.add_argument('--platform',default='linux/arm64')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--image',help='local Linux pool image, requires Docker host networking')
    group.add_argument('--wine',help='local Wine image with wine64 as its entry point')
    args = parser.parse_args()
    if not args.image and not args.binary:
        args.binary = 'build/public-pool.exe' if args.wine else 'build/public-pool'
    with tempfile.TemporaryDirectory(prefix='pp-release-') as tmp:
        run(args,Path(tmp))
