#!/usr/bin/env python3
"""Run a temporary solo server for a real LAN miner on private, wallet-free regtest."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading

from fees import fill
from miner import base58
from regtest import Node, eventually, process, web


def private_host(text):
    ip = ipaddress.IPv4Address(text)
    if not any(ip in ipaddress.ip_network(net) for net in
               ('127.0.0.0/8','10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
        raise argparse.ArgumentTypeError('Select a loopback or private LAN IPv4 address on this computer')
    return str(ip)


def check_first(node, template, address):
    """Verify the first coinbase and complete ordered transaction list independently in Core."""
    block_hash = node('getblockhash',template['height'])
    block = node('getblock',block_hash,2)
    coinbase = block['tx'][0]['vout'][0]
    assert coinbase['scriptPubKey']['address']==address
    assert round(coinbase['value']*100000000)==template['coinbasevalue']
    assert [tx['txid'] for tx in block['tx'][1:]]==[tx['txid'] for tx in template['transactions']]
    print('Core verified the test address, complete reward and all transactions in',block_hash,flush=True)


def run(args, root, stop):
    env = {k:v for k,v in os.environ.items() if not k.startswith(('POOL_','PG'))}
    node = Node(root,args.zmq)
    socket = root/'node.sock' if (args.ipc and os.name=='posix') else None
    address = base58(44)
    config = root/'regtest.toml'
    config.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
ipc_socket={json.dumps(str(socket) if socket else '')}
zmq_hashblock="{node.zmq}"
[stratum]
listen="{args.bind}:{args.port}"
max_connections=32
start_difficulty=4096
minimum_difficulty=256
[web]
listen="127.0.0.1:{args.web_port}"
[storage]
path={json.dumps(str(root/'hardware.sqlite3'))}
raw_days=7
''')
    with node.start(['-disablewallet'],ipc=socket):
        eventually(lambda:node('getblockchaininfo'))
        template = fill(node,address,64)
        for action in ('check-config','probe'):
            subprocess.run([args.binary,action,'--config',str(config)],env=env,check=True)
        with process([args.binary,'--config',str(config)],root/'server.log',env) as pool:
            def ready():
                assert pool.poll() is None,'Check the selected LAN address and ports'
                return web(args.web_port,'/health/ready')['ready']
            eventually(ready)
            print('Private regtest only. No monetary value. Stop with Ctrl+C to remove all test data.')
            print(f'Dashboard   http://127.0.0.1:{args.web_port}/#miner/{address}')
            print(f'Stratum V1  stratum+tcp://{args.bind}:{args.port}')
            print(f'Username    {address}.worker1')
            print('Password    x',flush=True)
            previous,verified = None,False
            while not stop.wait(1):
                if pool.poll() is not None:
                    raise RuntimeError('Pool stopped unexpectedly')
                p = web(args.web_port,'/api/v1/pool')
                state = {k:p[k] for k in ('online','connected','accepted','rejected','stale')}
                if state!=previous:
                    print(json.dumps(state),flush=True)
                    previous=state
                if not verified and p['accepted']>0 and node('getblockcount')>=template['height']:
                    check_first(node,template,address)
                    verified=True


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--bind',type=private_host,required=True,help='private LAN IPv4 of the pool computer')
    parser.add_argument('--port',type=int,default=3333)
    parser.add_argument('--web-port',type=int,default=8080)
    parser.add_argument('--ipc',action='store_true',help='use the Core 32.1 mining IPC socket on Unix')
    parser.add_argument('--zmq',action='store_true',help='add a loopback ZMQ notification source')
    options=parser.parse_args()
    if options.ipc and os.name!='posix':
        parser.error('--ipc requires a Unix build')
    done=threading.Event()
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,lambda *_:done.set())
    with tempfile.TemporaryDirectory(prefix='pp-lan-',dir='/tmp' if os.name=='posix' else None) as tmp:
        run(options,Path(tmp),done)
