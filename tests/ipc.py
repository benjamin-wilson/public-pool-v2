#!/usr/bin/env python3
"""Isolate Bitcoin Core's mining IPC path from ZMQ and RPC long polling."""
import argparse
from contextlib import contextmanager, ExitStack
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading

from fees import fill
from miner import Miner, base58, coinbase_branch
from regtest import Node, eventually, ports, process, web


@contextmanager
def relay(node):
    """Hold long poll requests while forwarding normal, authenticated RPCs."""
    release, waiting = threading.Event(), threading.Event()

    class Relay(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            data = self.rfile.read(int(self.headers['Content-Length']))
            if b'"longpollid"' in data:
                waiting.set()
                release.wait(12)
                self.close_connection = True
                return
            peer = http.client.HTTPConnection('127.0.0.1',node.port,timeout=8)
            try:
                peer.request('POST','/',data,headers={'Authorization':self.headers['Authorization'],
                                                      'Content-Type':'application/json'})
                result=peer.getresponse()
                body=result.read()
                self.send_response(result.status)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (OSError,http.client.HTTPException):
                self.close_connection = True
            finally:
                peer.close()

    with ThreadingHTTPServer(('127.0.0.1',0),Relay) as proxy:
        thread = threading.Thread(target=proxy.serve_forever,daemon=True)
        thread.start()
        try:
            yield proxy.server_port,waiting
        finally:
            release.set()
            proxy.shutdown()
            thread.join()


def run(binary,root):
    node = Node(root)
    target = root/'regtest/node.sock'
    socket = root/'pool.sock'
    port,api = ports(2)
    config = root/'ipc.toml'
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    pool = lambda: web(api,'/api/v1/pool')
    work = lambda: web(api,'/api/v1/network')
    def command(action):
        return [binary,action,'--config',str(config)]
    with node.start(ipc=target), relay(node) as (rpc,waiting):
        eventually(lambda:node('getblockchaininfo'))
        payout = base58(41)
        full = fill(node,payout,25)
        config.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{rpc}"
cookie_file={json.dumps(str(node.cookie))}
ipc_socket={json.dumps(str(socket))}
[stratum]
listen="127.0.0.1:{port}"
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'ipc.db'))}
''')
        subprocess.run(command('check-config'),check=True,env=env)
        offline = subprocess.run(command('probe'),capture_output=True,env=env)
        assert offline.returncode==1 and b'-1004' in offline.stderr and b'socket' in offline.stderr,offline
        other = root/'other'
        other.mkdir()
        foreign = Node(other)
        with foreign.start(ipc=other/'node.sock'):
            eventually(lambda:foreign('getblockchaininfo'))
            foreign('generatetoaddress',1,base58(71))
            mismatch = subprocess.run(command('probe'),capture_output=True,
                env=dict(env,POOL_BITCOIN_IPC_SOCKET=str(other/'node.sock')))
            assert mismatch.returncode==1 and b'-1005' in mismatch.stderr and b'tips differ' in mismatch.stderr,mismatch
        with process(command('run'),root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready'))
            assert pool()['ipc_enabled'] and not pool()['ipc_online']
            assert waiting.wait(timeout=3)
            with Miner(port,payout+'.ipc') as miner:
                first = miner.start()
                assert first[4]==coinbase_branch(full['transactions'])
                socket.symlink_to(target)
                eventually(lambda:pool()['ipc_online'])
                assert not pool()['ipc_notifications']
                matched = subprocess.check_output(command('probe'),env=env)
                assert b'tip matches RPC' in matched
                previous=work()
                parent = node('generateblock',payout,'[]')['hash']
                job = miner.job()
                current = work()
                assert job[1]!=first[1] and job[-1] and job[4]==first[4]
                assert current['source']=='ipc' and current['prevhash']==parent,current
                assert current['generation']==previous['generation']+1
                assert current['reward']==full['coinbasevalue']
                assert pool()['ipc_notifications']==1
                assert 'public_pool_ipc_notifications_total 1' in web(api,'/metrics')
                node('invalidateblock',parent)
                rollback = miner.job()
                assert rollback[-1] and rollback[1]==first[1]
                assert work()['source']=='ipc' and pool()['ipc_notifications']==2
                proof,digest = miner.solve(rollback)
                assert miner.request('submit',proof)['result']
                assert miner.job()[-1] and node('getbestblockhash')==digest
                block = node('getblock',digest,2)
                assert block['tx'][0]['vout'][0]['scriptPubKey']['address']==payout
                assert [t['txid'] for t in block['tx'][1:]]==[t['txid'] for t in full['transactions']]
                eventually(lambda:pool()['ipc_notifications']==3)
        print('PASS Core IPC late connection, matching probe, fee template, reorg and accepted block with long poll held and ZMQ off')


def restart(binary,root,server):
    """Keep the pool and miner alive across Core with and without IPC."""
    node = Node(root,True)
    target = root/'node.sock'
    port,api = ports(2)
    config = root/'restart.toml'
    profile = 'server' if server else 'standalone'
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    if server:
        env['POOL_STORAGE_POSTGRES'] = os.environ['POOL_STORAGE_POSTGRES']
    config.write_text(f'''network="regtest"
profile="{profile}"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
ipc_socket={json.dumps(str(target))}
zmq_hashblock="{node.zmq}"
[stratum]
listen="127.0.0.1:{port}"
workers=2
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'restart.db'))}
''')
    pool = lambda: web(api,'/api/v1/pool')
    work = lambda: web(api,'/api/v1/network')
    payout = base58(55)
    with ExitStack() as nodes:
        def start(with_socket):
            nodes.enter_context(node.start(ipc=target if with_socket else None))
            eventually(lambda:node('getblockchaininfo'))
        start(True)
        node('generatetoaddress',1,payout)
        cookie = node.cookie.read_bytes()
        with process([binary,'run','--config',str(config)],root/'pool.log',env):
            eventually(lambda:pool()['online'] and pool()['ipc_online'] and pool()['storage_ok'])
            assert pool()['profile']==profile
            with Miner(port,payout+'.restart') as miner:
                first = miner.start()
                nodes.close()
                eventually(lambda:not pool()['ipc_online'] and not pool()['online'])
                start(False)
                assert node.cookie.read_bytes()!=cookie
                eventually(lambda:pool()['online'])
                assert not pool()['ipc_online']
                parent = node('generateblock',payout,'[]')['hash']
                fallback = miner.job()
                assert fallback[-1] and fallback[1]!=first[1]
                current = work()
                assert current['prevhash']==parent and current['source'] in ('longpoll','zmq','tip'),current
                assert pool()['ipc_notifications']==0
                nodes.close()
                eventually(lambda:not pool()['online'])
                start(True)
                eventually(lambda:pool()['online'] and pool()['ipc_online'])
                proof,digest = miner.solve(fallback)
                assert miner.request('submit',proof)['result']
                assert miner.job()[-1] and node('getbestblockhash')==digest
                eventually(lambda:pool()['ipc_notifications']==1)
                assert pool()['connected']==1 and pool()['missed_events']==0
    print('PASS',profile,'miner stayed connected through two Core restarts, cookie rotation, IPC fallback and reconnect')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--server',action='store_true',help='use the private TimescaleDB fixture for the restart test')
    args = parser.parse_args()
    if not args.server:
        with tempfile.TemporaryDirectory(prefix='pp-ipc-',dir='/tmp') as tmp:
            run(args.binary,Path(tmp))
    with tempfile.TemporaryDirectory(prefix='pp-restart-',dir='/tmp') as tmp:
        restart(args.binary,Path(tmp),args.server)
