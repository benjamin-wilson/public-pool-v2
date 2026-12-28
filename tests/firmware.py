#!/usr/bin/env python3
"""Run the Bitaxe ESP-Miner V1 parser and ASIC job builder on private regtest.

Uses a local firmware checkout and yyjson. No device, firmware flashing,
remote destinations, user Bitcoin configuration or shared-pool work.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

from fees import fill
from miner import base58
from regtest import Node, eventually, ports, process, web

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def build(args, tmp):
    source = args.source.resolve()/'components'
    stratum = source/'stratum'
    jobs = source/'mining_job'
    yy = (args.yyjson or source/'yyjson/yyjson')/'src'
    if not (yy/'yyjson.c').exists():
        raise FileNotFoundError('Supply --yyjson PATH to the matching checked-out yyjson submodule.')
    for name in ['esp_log','esp_app_desc','esp_attr','esp_psram','esp_transport','esp_transport_tcp',
                 'esp_transport_ssl','esp_crt_bundle','esp_timer','esp_heap_caps','esp_err','psa/crypto',
                 'lwip/sockets','lwip/netdb']:
        header = tmp/(name+'.h')
        header.parent.mkdir(parents=True,exist_ok=True)
        header.write_text('#include "host.h"\n')
    # ESP32 unsigned long has 32 bits. Match the 32-bit printf arguments
    # on a 64-bit POSIX host. All parser and job logic is compiled as-is.
    api = tmp/'stratum_api.c'
    api.write_text((stratum/'stratum_api.c').read_text().replace('%08lx','%08x'))
    sources = [api, HERE/'bitaxe/peer.c', yy/'yyjson.c',
               *(stratum/name for name in ['stratum_rx_stream.c','hash_bytes.c','utils.c','mining.c','mining_job.c']),
               jobs/'miner_job.c',jobs/'asic_job.c']
    includes = [tmp,HERE/'bitaxe',yy,stratum/'include',jobs/'include',ROOT/'vendor/include']
    peer = tmp/'peer'
    sanitizers = 'undefined' if sys.platform=='darwin' else 'address,undefined'
    subprocess.run([os.environ.get('CC','cc'),'-std=gnu11','-O0','-g',
                    *(['-fsanitize='+sanitizers, '-fno-sanitize-recover=all'] if args.sanitize else []),
                    *(f'-I{inc}' for inc in includes),*sources,
                    f'-L{ROOT}/vendor/lib','-lcrypto','-lm','-o',peer],check=True)
    return peer


def run(args,root):
    peer = build(args,root)
    network = root/'core'
    network.mkdir()
    node = Node(network,True)
    with node.start():
        eventually(lambda: node('getblockchaininfo'))
        address = node('decodescript','51')['segwit']['address']
        template = fill(node,base58(2),253)
        listen,api = ports(2)
        path=root/'pool.toml'
        path.write_text(f'''network="regtest"
[bitcoin]
rpc_url="http://127.0.0.1:{node.port}"
cookie_file={json.dumps(str(node.cookie))}
zmq_hashblock="{node.zmq}"
[stratum]
listen="127.0.0.1:{listen}"
[web]
listen="127.0.0.1:{api}"
[storage]
path={json.dumps(str(root/'state.db'))}
''')
        env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
        with process([args.binary,'--config',str(path)],root/'pool.log',env):
            eventually(lambda: web(api,'/health/ready')['ready'])
            with socket.create_connection(('127.0.0.1',listen)) as conn:
                result = subprocess.check_output([peer,str(conn.fileno()),address+'.bitaxe'],
                                                 pass_fds=(conn.fileno(),),text=True,timeout=15).strip()
                assert node('getbestblockhash')==result
                block = node('getblock',result,1)
                assert block['tx'][1:]==[tx['txid'] for tx in template['transactions']]
                coinbase = node('getrawtransaction',block['tx'][0],1,result)
                output = coinbase['vout'][0]
                assert output['scriptPubKey']['address']==address
                assert round(output['value']*100000000)==template['coinbasevalue']
                active = web(api,'/api/v1/miners/'+address)
                assert active['accepted']==1 and active['workers'][0]['agent']=='bitaxe/BM1370/host-regtest'
                print('PASS ESP-Miner host parser, job builder, version roll, difficulty revision, '
                      'extranonce subscription, full-reward block and clean replacement')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=ROOT.parent/'ESP-Miner')
    parser.add_argument('--yyjson',type=Path)
    parser.add_argument('--binary',default='build/public-pool')
    parser.add_argument('--sanitize',action='store_true')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-bitaxe-') as tmp:
        run(args,Path(tmp))
