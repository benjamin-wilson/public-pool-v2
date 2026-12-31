#!/usr/bin/env python3
"""Two isolated solo sites on one fresh, loopback-only Bitcoin Core regtest chain."""
import argparse
from contextlib import ExitStack
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile

from miner import Miner, base58
from regtest import Node, eventually, ports, process, web

FEED = '/api/v1/federation'


def request(port, path, token=None, status=200):
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        client.request('GET', path, headers=headers)
        response = client.getresponse()
        assert response.status == status, (path, response.status)
        assert response.getheader('Cache-Control') == 'no-store'
        data = response.read(8193)
        assert len(data) <= 8192
        if status == 200:
            return json.loads(data)
        assert b'digest' not in data and b'identity' not in data
    finally:
        client.close()


def run(binary, root, reader, docker):
    node = Node(root, True)
    address = base58(2581)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('POOL_', 'REGION_', 'PG', 'POSTGRES_'))}
    sites = []
    with ExitStack() as databases, node.start():
        eventually(lambda: node('getblockchaininfo'))
        node('generatetoaddress', 1, address)
        for tag in ['us-01', 'de-01']:
            tcp, api = ports(2)
            cfg = root / (tag + '.toml')
            cfg.write_text(f'''network = "regtest"
[bitcoin]
rpc_url = "http://127.0.0.1:{node.port}"
cookie_file = {json.dumps(str(node.cookie))}
zmq_hashblock = "{node.zmq}"
[stratum]
listen = "127.0.0.1:{tcp}"
minimum_difficulty = 0.000001
start_difficulty = 0.000001
[web]
listen = "127.0.0.1:{api}"
[storage]
path = {json.dumps(str(root / (tag + ".db")))}
''')
            site_env = env
            if docker:
                from server import docker_database
                # Each region owns the full history of its own work.
                site_env = dict(databases.enter_context(docker_database()), POOL_PROFILE='server')
            token = secrets.token_hex(32)
            sites.append((tag,tcp,api,token,[binary,'--config',str(cfg)],
                          dict(site_env,POOL_WEB_FEDERATION_SITE_ID=tag,POOL_WEB_FEDERATION_SCORE_TOKEN=token)))
        _, _, api, _, command, _ = sites[0]
        disabled = {k:v for k,v in sites[0][-1].items() if not k.startswith('POOL_WEB_FEDERATION_')}
        with process(command, root/'disabled.log', disabled):
            eventually(lambda: web(api, '/health/admit'))
            request(api, FEED, status=404)
            request(api, FEED + '/scores', status=404)
        print('PASS default configuration exports no regional data')
        with ExitStack() as stack:
            miners, jobs, hashes = [], [], []
            for tag, tcp, api, token, command, settings in sites:
                stack.enter_context(process(command, root/(tag+'.log'), settings))
                eventually(lambda: web(api, '/health/admit'))
                assert web(api, '/api/v1/pool')['profile'] == ('server' if docker else 'standalone')
                request(api, FEED+'?range=1h', status=400)
                request(api, FEED+'/scores', status=404)
                request(api, FEED+'/scores', sites[1 if tag=='us-01' else 0][3], status=404)
                request(api, FEED+'/scores?x=1', token, status=400)
                worker = stack.enter_context(Miner(tcp,address+'.same-label'))
                miners.append(worker)
                jobs.append(worker.start())
            # Two different sites find blocks for the same payout identity.
            for i in [0,1,1]:
                proof, digest = miners[i].solve(jobs[i],qualify=True)
                assert miners[i].request('submit',proof)['result']
                hashes.append(digest)
                eventually(lambda: node('getbestblockhash') == digest)
                block = node('getblock',digest,2)
                payouts = [out for out in block['tx'][0]['vout'] if out['value']]
                assert len(payouts)==1 and payouts[0]['scriptPubKey']['address']==address
                # Fresh chain, no fees or halving in the first four blocks.
                assert payouts[0]['value']==50
                jobs = [miner.job() for miner in miners]
            def ready():
                snapshots = [web(site[2],FEED) for site in sites]
                if len({s['sample_end'] for s in snapshots}) > 1:
                    return False
                for i,s in enumerate(snapshots):
                    if s['prevhash'] != hashes[-1] or s['windows'][0]['accepted'] != i+1:
                        return False
                return snapshots
            snapshots = eventually(ready,25)
            ids = set()
            for i, (tag, tcp, api, token, command, settings) in enumerate(sites):
                feed = snapshots[i]
                assert feed['site_id'] == tag and feed['scope'] == 'local-solo'
                assert feed['network'] == 'regtest' and feed['fee_bps'] == 0 and feed['online']
                assert feed['sample_end'] % 5 == 0 and feed['observed_at'] > feed['sample_end']
                assert feed['stats_ok'] and feed['local_ok'] and feed['storage_ok']
                assert feed['schema_version'] == 1
                assert feed['connected'] == feed['active_workers'] == 1
                assert feed['active_worker_window_seconds'] == 300 and feed['best'] > 0
                assert int(feed['run_totals']['accepted']) == i+1
                assert [w['seconds'] for w in feed['windows']] == [60,300+feed['sample_end']%60]
                for window in feed['windows']:
                    assert not window['complete'] and window['credited_micro'] == str(i+1)
                    assert window['accepted'] == i+1
                assert all(value not in json.dumps(feed) for value in
                           [address,token,'same-label','digest','identity','cookie','template_id','session','rejected','stale'])
                scoreboard = request(api,FEED+'/scores',token)
                assert len(scoreboard['rows']) == 1 and address not in json.dumps(scoreboard)
                row = scoreboard['rows'][0]
                ids.add(row['identity'])
                assert row['digest'] == (hashes[0] if i == 0 else min(hashes[1:]))
                public = request(api,'/api/v1/high-scores')
                assert row['identity'] not in json.dumps(public) and row['digest'] not in json.dumps(public)
                assert len(web(api,'/api/v1/blocks')) == i+1
                assert request(api,FEED)['boot_id'] == feed['boot_id']
            assert len(ids) == 1 and snapshots[0]['boot_id'] != snapshots[1]['boot_id']
            assert sum(int(s['windows'][0]['credited_micro']) for s in snapshots)==3
            print('PASS two regional feeds, three full solo payouts, two working sessions and one ranked miner')
            if reader:
                test_env = dict(env,REGION_TEST_INPUT=json.dumps(dict(
                    ports=[s[2] for s in sites], tokens=[s[3] for s in sites], address=address, blocks=hashes)))
                subprocess.run(['node', 'tests/regions-live.mjs'], env=test_env, check=True, timeout=90)
        tag, _, api, token, command, settings = sites[0]
        with process(command,root/'restart.log',settings):
            snap = eventually(lambda:web(api,FEED))
            assert snap['site_id']==tag and snap['boot_id']!=snapshots[0]['boot_id']
            assert snap['run_totals']['accepted']=='0' and snap['windows'][0]['credited_micro']=='0'
            assert not snap['windows'][0]['complete'] and snap['best']==snapshots[0]['best']
            assert request(api,FEED+'/scores',token)['rows'][0]['identity'] in ids
            print('PASS restart resets live windows and preserves the historical best and ranking')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/public-pool')
    parser.add_argument('--reader', action='store_true')
    parser.add_argument('--docker', action='store_true', help='start two isolated TimescaleDB containers')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-regions-') as tmp:
        run(str(Path(args.binary).resolve()),Path(tmp),args.reader,args.docker)
