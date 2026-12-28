#!/usr/bin/env python3
"""Check that idle GBT long polls do not leak RPC workers on a quiet chain."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time

from miner import Miner, base58
from regtest import Node, eventually, ports, process, web


def run(binary, seconds, root):
    node = Node(root)
    port, api = ports(2)
    config = root/'quiet.toml'
    config.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
[stratum]
listen="127.0.0.1:{port}"
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'pool.db'))}
''')
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    with node.start(['-disablewallet']):
        node.flags.append('-rpcclienttimeout=4')
        eventually(lambda:node('getblockchaininfo'))
        node('generatetoaddress',1,base58(1))
        def polls():
            return sorted(r['duration'] for r in node('getrpcinfo')['active_commands']
                          if r['method']=='getblocktemplate' and r['duration']>1000000)
        with process([binary,'--config',str(config)],root/'pool.log',env):
            eventually(lambda:web(api,'/health/ready'))
            eventually(polls)
            start = time.monotonic()
            previous = 0
            while time.monotonic()-start < seconds:
                time.sleep(min(10,max(0,seconds-(time.monotonic()-start))))
                active = polls()
                assert len(active)==1 and active[0]>previous, active
                previous = active[0]
                assert web(api,'/health/ready')['ready']
            with Miner(port,base58(2)+'.quiet') as peer:
                job = peer.start()
                proof,digest = peer.solve(job)
                assert peer.request('submit',proof)['result']
                assert peer.job()[-1] and node('getbestblockhash')==digest
                eventually(polls)
            before_stop = time.monotonic()
        assert time.monotonic()-before_stop < 6
        print('PASS one uninterrupted Core long poll for',seconds,'seconds, accepted block and prompt shutdown')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--seconds',type=int,default=105)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-quiet-') as tmp:
        run(args.binary,args.seconds,Path(tmp))
