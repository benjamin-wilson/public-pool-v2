#!/usr/bin/env python3
"""Exercise the embedded dashboard with a live regtest miner and a browser."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from miner import Miner, base58
from regtest import Node, eventually, ports, process, web


def run(args, root):
    node = Node(root, True)
    ipc = root/'node.sock' if list(Path(args.binary).parent.glob('libpool-tip.*')) else None
    with node.start(ipc=ipc):
        eventually(lambda: node('getblockchaininfo'))
        address = node('decodescript', '51')['segwit']['address']
        node('generatetoaddress', 1, base58(1))
        listen, api = ports(2)
        path = root/'dashboard.toml'
        path.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
zmq_hashblock="{node.zmq}"
ipc_socket={json.dumps(str(ipc) if ipc else '')}
[stratum]
listen="127.0.0.1:{listen}"
minimum_difficulty=0.000001
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'stats.db'))}
''')
        env = {k: v for k, v in os.environ.items() if not k.startswith('POOL_')}
        with process([args.binary, '--config', str(path)], root/'pool.log', env):
            eventually(lambda: web(api, '/health/ready')['ready'])
            if ipc:
                eventually(lambda: web(api, '/api/v1/pool')['ipc_online'])
            # The regtest network accepts blocks well below the assigned
            # share target. Exercise that empty chart separately from a
            # second address with one qualifying share.
            zero=base58(67)
            with Miner(listen,zero+'.block') as block:
                proof, digest = block.solve(block.start())
                assert block.request('submit',proof)['result'] and block.job()[-1]
                eventually(lambda:web(api,'/api/v1/pool')['accepted']==1)
            eventually(lambda:web(api,'/api/v1/pool')['connected']==0)
            if ipc:
                eventually(lambda:web(api,'/api/v1/pool')['ipc_notifications']==1)
            with (Miner(listen, address+'.workshop') as miner,
                  Miner(listen, address+'.<b>south</b>') as other):
                job = miner.start('d=0.000001')
                other.start('d=50000000000000000000.000001')
                proof, digest = miner.solve(job,qualify=True)
                assert miner.request('submit', proof)['result']
                assert miner.job()[-1]
                eventually(lambda: any(b['hash'] == digest and b['status'] == 'accepted'
                                       for b in web(api, '/api/v1/blocks')))
                eventually(lambda: web(api, f'/api/v1/miners/{address}/hashrate?range=1h')['points'])
                subprocess.run(['node', str(Path(__file__).with_suffix('.cjs')),
                                f'http://127.0.0.1:{api}', str(listen), address, args.screenshots,
                                'ipc' if ipc else '',zero,args.browser],
                               check=True, env=env, timeout=90)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/public-pool')
    parser.add_argument('--screenshots', default='', help='optional screenshot directory')
    parser.add_argument('--browser', choices=['chrome', 'firefox', 'webkit'], default='chrome')
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-ui-',dir='/tmp' if os.name=='posix' else None) as temp:
        run(options, Path(temp))
