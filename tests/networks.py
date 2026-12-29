#!/usr/bin/env python3
"""Run pool probes on isolated genesis-only chains. No public P2P or mining.

Every chain has two temporary loopback-only Core nodes to satisfy GBT's peer
requirement. Core proposal mode checks our job without requiring proof of work.
Test-only IBD overrides below are for these disposable datadirs exclusively.
"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import urllib.error

from miner import Miner, base58, sha256d
from regtest import Node, eventually, ports, process, web


def private_pair(stack, root, chain, challenge):
    port = ports(1)[0]
    peers = []
    for i in range(2):
        data = root/str(i)
        data.mkdir()
        node = Node(data)
        node.flags[0] = '-chain='+chain
        args = ['bitcoind', *node.flags, '-printtoconsole=0', '-listenonion=0', '-dnsseed=0',
                '-dns=0', '-discover=0', '-fixedseeds=0', '-onlynet=ipv4', '-disablewallet=1',
                '-minimumchainwork=0', '-maxtipage=2000000000']
        if challenge:
            args += ['-signetchallenge='+challenge]
        if i:
            args += ['-listen=0',f'-connect=127.0.0.1:{port}']
        else:
            args += ['-listen=1',f'-bind=127.0.0.1:{port}','-connect=0']
        proc = stack.enter_context(process(args, data/'node.log'))
        eventually(lambda:proc.poll() is not None or node('getblockchaininfo'))
        assert proc.poll() is None
        peers.append(node)
    node = peers[0]
    eventually(lambda:node('getconnectioncount')==1)
    for peer in peers:
        info, = peer('getpeerinfo')
        assert info['addr'].startswith('127.0.0.1:') and peer('getblockcount')==0
    node.cookie = node.root / ('' if chain=='main' else chain) / '.cookie'
    return node


def proposal(node, miner, job, address):
    _, prev, first, second, branch, version, bits, timestamp, clean = job
    assert not branch and clean
    height = node('getblockcount')
    parent = bytes.fromhex(node('getbestblockhash'))[::-1]
    assert b''.join(bytes.fromhex(prev[i:i+8])[::-1] for i in range(0,64,8))==parent
    base = bytes.fromhex(first+miner.extra1+'00'*8+second)
    tx = node('decoderawtransaction',base.hex())
    assert tx['vout'][0]['scriptPubKey']['address']==address and tx['vout'][0]['value']==50
    header = struct.pack('<I',int(version,16))+parent+sha256d(base)
    header += struct.pack('<III',int(timestamp,16),int(bits,16),0)
    raw = base
    if len(tx['vout'])==2:
        assert tx['vout'][1]['scriptPubKey']['hex'].startswith('6a24aa21a9ed')
        raw = base[:4]+b'\x00\x01'+base[4:-4]+b'\x01\x20'+bytes(32)+base[-4:]
    data = (header+b'\x01'+raw).hex()
    result = node('getblocktemplate',json.dumps(dict(mode='proposal',data=data)))
    assert result in ('', None), result
    assert node('getblockcount')==height


def pool_config(root, node, network):
    port,api = ports(2)
    config = root/'pool.toml'
    config.write_text(f'''network="{network}"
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
    return config,port,api


def header_gap(binary, root):
    """Core can return a valid-looking GBT before it has the known blocks."""
    source_dir = root/'source'
    source_dir.mkdir()
    node,source = Node(root),Node(source_dir)
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    with node.start(),source.start():
        for peer in (node,source):
            eventually(lambda:peer('getblockchaininfo')['chain']=='regtest')
        address = base58(31)
        hashes = source('generatetoaddress',6,address)
        for digest in hashes[:2]:
            assert node('submitblock',source('getblock',digest,0)) in ('',None)
        for digest in hashes[2:]:
            node('submitheader',source('getblockheader',digest,'false'))
        state = node('getblockchaininfo')
        assert not state['initialblockdownload'] and state['blocks']==2 and state['headers']==6
        config,port,api = pool_config(root,node,'regtest')
        probe = subprocess.run([binary,'probe','--config',str(config)],env=env,capture_output=True,timeout=10)
        assert probe.returncode==1 and b'-1008' in probe.stderr,probe
        log = root/'pool.log'
        with process([binary,'--config',str(config)],log,env):
            eventually(lambda:'block and header heights' in log.read_text())
            eventually(lambda:web(api,'/health/live'))
            for path in ('/health/ready','/health/admit'):
                try:
                    web(api,path)
                except urllib.error.HTTPError as exc:
                    assert exc.code==503
                else:
                    raise AssertionError(f'{path} succeeded during catch-up')
            assert web(api,'/api/v1/network') is None
            for digest in hashes[2:]:
                assert node('submitblock',source('getblock',digest,0)) in ('',None)
            eventually(lambda:web(api,'/health/ready'))
            assert web(api,'/health/admit')['admit']
            job = web(api,'/api/v1/network')
            assert job['generation']==1 and job['prevhash']==hashes[-1] and job['height']==7,job
            with Miner(port,address+'.check') as miner:
                proposal(node,miner,miner.start(),address)
            print('PASS Core out of IBD with 2 blocks and 6 headers, no early work, first job at 7')


def run(binary, root, chain, challenge):
    with ExitStack() as stack:
        node = private_pair(stack,root,chain,challenge)
        network = 'mainnet' if chain=='main' else chain
        config,port,api = pool_config(root,node,network)
        env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
        probe = subprocess.run([binary,'probe','--config',str(config)], capture_output=True,env=env)
        if chain=='signet' and not challenge:
            assert probe.returncode and b'unsupported' in probe.stderr,probe.stderr
            print('PASS default signet challenge rejected without an authorized signer')
            return
        assert probe.returncode==0 and b'height=1' in probe.stdout,probe.stderr
        stack.enter_context(process([binary,'--config',str(config)],root/'pool.log',env))
        eventually(lambda:web(api,'/health/ready'))
        assert web(api,'/api/v1/pool')['network']==network
        for address in [base58(12,0 if chain=='main' else 111), node('decodescript','51')['segwit']['address']]:
            with Miner(port,address+'.check') as m:
                proposal(node,m,m.start(),address)
        print('PASS',network,'isolated genesis, chain probe, legacy and P2WSH full-reward proposals')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    binary = parser.parse_args().binary
    with tempfile.TemporaryDirectory(prefix='pp-headers-') as tmp:
        header_gap(binary,Path(tmp))
    for chain,challenge in [('main',''),('testnet4',''),('signet','51'),('signet','')]:
        with tempfile.TemporaryDirectory(prefix='pp-net-') as tmp:
            run(binary,Path(tmp),chain,challenge)
