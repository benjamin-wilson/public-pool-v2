#!/usr/bin/env python3
"""Run against a fresh isolated, non-networked Bitcoin Core regtest node."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from miner import Miner, sha256d, credit
from verify_history import verify_postgres, verify_sqlite, replay, check_reader_isolation


def check_pool_tag(block):
    # Inspect the transaction returned by Bitcoin Core after acceptance.
    script = bytes.fromhex(block['tx'][0]['vin'][0]['coinbase'])
    assert 2 <= len(script) <= 100
    height = script[0]
    offset = 1 + height if 1 <= height <= 5 else 1
    assert script[offset] == len(script) - offset - 1
    assert script[offset + 1:].startswith(b'Public-Pool')


def web(port, path):
    with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=4) as r:
        assert r.status == 200 and r.headers['X-Content-Type-Options'] == 'nosniff'
        if r.headers.get_content_type() == 'application/json':
            return json.load(r)
        return r.read().decode()


def ports(n):
    held = []
    try:
        for _ in range(n):
            s = socket.socket()
            s.bind(('127.0.0.1', 0))
            held.append(s)
        return [s.getsockname()[1] for s in held]
    finally:
        for s in held:
            s.close()


def eventually(test, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            value = test()
            if value:
                return value
        except (ConnectionError, OSError, subprocess.CalledProcessError):
            pass
        time.sleep(.05)
    raise AssertionError(f'timed out waiting for {test}')


@contextmanager
def process(argv, log, env=None):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name=='nt' else 0
    with open(log, 'w') as output:
        proc = subprocess.Popen(argv, stdout=output, stderr=subprocess.STDOUT, env=env, creationflags=flags)
        try:
            yield proc
        except BaseException:
            print(Path(log).read_text()[-2500:])
            raise
        finally:
            if proc.poll() is None:
                if os.name=='nt':
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            if proc.returncode:
                raise AssertionError(f'{argv[0]} exited with {proc.returncode}\n{Path(log).read_text()[-2500:]}')


class Node:
    def __init__(self, root, zmq=False):
        self.root = root
        self.port, self.zmq_port = ports(2)
        self.flags = ['-regtest', '-datadir=' + str(self.root), f'-rpcport={self.port}']
        self.zmq = f'tcp://127.0.0.1:{self.zmq_port}' if zmq else ''
        self.cookie = root / 'regtest' / '.cookie'

    def start(self, extra=(), ipc=None):
        args = ['bitcoind', *self.flags, '-listen=0', '-connect=0', '-dnsseed=0',
                '-discover=0', '-rpcthreads=8', '-printtoconsole=0', '-fallbackfee=0.0001']
        if ipc:
            args = ["bitcoin", "-m", "node", "-ipcbind=unix:"+str(ipc), *args[1:]]
        args.extend(extra)
        if self.zmq:
            args.append('-zmqpubhashblock=' + self.zmq)
        return process(args, self.root / 'node.log')

    def __call__(self, *args):
        value = subprocess.check_output(['bitcoin-cli', *self.flags, *map(str, args)],
                                        stderr=subprocess.PIPE, text=True).strip()
        try:
            return json.loads(value)
        except ValueError:
            return value


def wait_ready(path, proc):
    assert proc.poll() is None
    return 'Published job' in path.read_text()


def run(args, root):
    node = Node(root, args.zmq)
    server = str(Path(args.binary).resolve())
    env = {k: v for k, v in os.environ.items() if not k.startswith('POOL_')}
    cert, key = root / 'cert.pem', root / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(key),
                    '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
                    '-addext', 'subjectAltName=DNS:localhost'], check=True, stderr=subprocess.DEVNULL)
    with node.start():
        eventually(lambda: node('getblockchaininfo'))
        node('createwallet', 'local')
        addresses = [node('getnewaddress', '', kind) for kind in ('bech32', 'bech32m', 'legacy', 'p2sh-segwit')]
        node('generatetoaddress', 101, addresses[0])
        tx = node('sendtoaddress', addresses[1], '1.23')
        expected = node('getblocktemplate', '{"rules":["segwit"]}')
        assert tx in [t['txid'] for t in expected['transactions']]
        rpc = f'http://127.0.0.1:{node.port}'
        listen, secure, api = ports(3)
        path = root / 'pool.toml'
        config = f'''network = "regtest"
profile = "{args.profile}"
[bitcoin]
rpc_url = "{rpc}"
cookie_file = {json.dumps(str(node.cookie))}
zmq_hashblock = "{node.zmq}"
[stratum]
listen = "127.0.0.1:{listen}"
tls_listen = "127.0.0.1:{secure}"
certificate = {json.dumps(str(cert))}
private_key = {json.dumps(str(key))}
workers = 2
start_difficulty = 4
[operator]
fee_basis_points = 125
address = "{addresses[3]}"
[web]
listen = "127.0.0.1:{api}"
[storage]
path = {json.dumps(str(root / "stats.db"))}
raw_days = 14
'''
        path.write_text(config)
        if args.profile == 'server':
            env['POOL_STORAGE_POSTGRES'] = os.environ['POOL_STORAGE_POSTGRES']
        cmd = [server, '--config', str(path)]
        sample = root/'example.toml'
        init = [server, 'init', '--config', str(sample)]
        subprocess.run(init,env=env,check=True,stdout=subprocess.PIPE)
        assert 'standalone' in sample.read_text()
        sample.write_text('# operator edits')
        assert subprocess.run(init,env=env,capture_output=True).returncode != 0
        assert sample.read_text()=='# operator edits'
        wrong_network = dict(env,POOL_NETWORK='mainnet',POOL_OPERATOR_FEE_BASIS_POINTS='0')
        assert subprocess.run([server,'probe','--config',str(path)],env=wrong_network,capture_output=True).returncode != 0
        for action in ('check-config', 'probe'):
            subprocess.run(
                [server, action, '--config', str(path)], env=env, check=True)
        # A service should never prompt on a controlling terminal for a key password.
        encrypted = root/'locked.pem'
        subprocess.run(['openssl','pkey','-in',str(key),'-aes-256-cbc','-passout','pass:regtest',
                        '-out',str(encrypted)], check=True)
        locked = dict(env, POOL_STRATUM_PRIVATE_KEY=str(encrypted))
        check = subprocess.run([server,'check-config','--config',str(path)],
                               env=locked,timeout=5,capture_output=True,input=b'regtest\n')
        assert check.returncode == 2 and b'unencrypted PEM' in check.stderr and b'pass phrase' not in check.stderr
        env['POOL_BITCOIN_USER'], env['POOL_BITCOIN_PASSWORD'] = node.cookie.read_text().strip().split(':', 1)
        log = root / 'server.log'
        test_env = env.copy()
        if args.outage:
            assert args.profile == 'server'
            test_env['POOL_STORAGE_POSTGRES'] = f"host=127.0.0.1 port={ports(1)[0]} dbname=pool"
        with process(cmd, log, test_env) as proc:
            eventually(lambda: wait_ready(log, proc))
            with Miner(listen, addresses[0]+'.one') as miner, Miner(secure, addresses[1]+'.two', str(cert)) as other:
                assert web(api,'/health/live')['live'] and web(api,'/health/ready')['ready']
                assert 'Public Pool' in web(api,'/')
                assert 'drawArraysInstanced' in web(api,'/particles.js')
                assert 'mining' in web(api,'/app.js').lower() or 'pool' in web(api,'/app.js').lower()
                assert 'public_pool_ready 1' in web(api,'/metrics')
                for uri,status in [('/api/v1/miners/bad',400),('/api/v1/unknown',404)]:
                    try:
                        web(api,uri)
                        raise AssertionError(f'expected HTTP {status}')
                    except urllib.error.HTTPError as error:
                        assert error.code==status
                job = miner.start('d=16')
                second = other.start()
                assert job[-1] and second[-1] and job[4] and job[3] != second[3]
                assert miner.extra1 != other.extra1 and miner.difficulty == 16 and other.difficulty == 4
                assert miner.request('suggest_difficulty', [0])['error']
                assert miner.request('suggest_difficulty', [8])['result']
                updated = miner.job()
                assert not updated[-1] and miner.difficulty == 8 and updated[0] != job[0]
                assert miner.request('submit', miner.solve(job, False)[0])['error'][0] == 23
                bad, _ = miner.solve(job)
                bad[-1] = '80000000'
                assert miner.request('submit', bad)['error'][0] == 20
                proof, digest = miner.solve(job)
                assert miner.request('submit', proof)['result'] is True
                after = other.job()
                assert miner.job()[-1] and after[-1]
                assert node('getbestblockhash') == digest
                block = node('getblock', digest, 2)
                check_pool_tag(block)
                assert tx in [t['txid'] for t in block['tx']]
                outputs = block['tx'][0]['vout']
                total = expected['coinbasevalue']
                fee = total * 125 // 10000
                assert total > 5000000000
                assert round(outputs[0]['value'] * 1e8) == total - fee
                assert outputs[0]['scriptPubKey']['address'] == addresses[0]
                assert round(outputs[1]['value'] * 1e8) == fee
                assert outputs[1]['scriptPubKey']['address'] == addresses[3]
                assert miner.request('submit', proof)['error'][0] == 22
                assert other.request('submit', other.solve(second, False)[0])['error'][0] == 21
                proof2, digest2 = other.solve(after)
                assert other.request('submit', proof2)['result']
                assert miner.job()[-1] and other.job()[-1]
                assert node('getbestblockhash') == digest2
                eventually(lambda:web(api,'/api/v1/pool')['accepted']==2)
                live = web(api,'/api/v1/pool')
                assert live['connected']==2 and live['miners']==2
                earned = [credit(digest,16000000),credit(digest2,4000000)]
                active = sum(amount>0 for amount in earned)
                assert live['active_workers']==active and live['active_worker_window_seconds']==300
                activity = web(api,'/api/v1/diagnostics')['worker_activity']
                assert activity==dict(connected=2,active=active,uncredited=2-active,expired=0,
                                      no_submissions=0,window_seconds=300),activity
                metrics = web(api,'/metrics').splitlines()
                assert f'public_pool_active_workers {active}' in metrics
                assert 'public_pool_active_worker_window_seconds 300' in metrics
                assert live['rejected']==4 and live['stale']==1 and not live['missed_events']
                reasons = dict(stale_tip=1, low_difficulty=1, duplicate=1, invalid=1, expired_job=0, unknown_job=0)
                eventually(lambda: web(api, '/api/v1/diagnostics')['rejections'] == reasons)
                if args.outage:
                    try:
                        web(api, '/health/admit')
                        raise AssertionError('Admission should fail closed during the database outage')
                    except urllib.error.HTTPError as error:
                        assert error.code == 503
                    assert web(api, '/health/ready')['ready']
                else:
                    eventually(lambda: web(api, '/health/admit')['admit'])
                assert (live['hashrate']>0)==bool(sum(earned))
                primary = '/api/v1/miners/'+addresses[0]
                status = web(api,primary)
                assert status['workers'][0]['worker']=='one' and status['workers'][0]['difficulty']==8
                assert status['accepted']==1 and status['best']>0
                assert status['active_workers']==int(earned[0]>0)
                assert status['workers'][0]['active']==bool(earned[0])
                assert web(api,primary+'/workers?offset=1')==[]
                assert web(api,'/api/v1/miners/'+addresses[1]+'/workers')[0]['tls']
                eventually(lambda:len(web(api,'/api/v1/blocks'))==2)
                # Older pages use the local journal even during a PG outage.
                blocks = web(api,'/api/v1/blocks')
                assert web(api,'/api/v1/blocks?before='+blocks[0]['hash'].upper())==blocks[1:]
                assert web(api,'/api/v1/blocks?before='+blocks[1]['hash'])==[]
                for invalid in ['/api/v1/blocks?before=xyz',primary+'/history?offset=-1',
                                primary+'/history?offset=1000001',primary+'/history?offset=work']:
                    try:
                        web(api,invalid)
                    except urllib.error.HTTPError as e:
                        assert e.code==400
                    else:
                        raise AssertionError(invalid)
                eventually(lambda:web(api,'/api/v1/diagnostics')['sent']==2)
                assert live['missed_shares']==0 and live['local_ok']
                if args.outage:
                    assert not live['storage_ok'] and not live['postgres_ok']
                    eventually(lambda:web(api,'/api/v1/pool')['journal_shares']==2)
                    assert 'public_pool_journal_shares 2' in web(api,'/metrics')
                print('PASS configuration checks, health, metrics, miner API, block history and diagnostics')
                print(f'PASS {args.profile}: plaintext + TLS, two blocks, SegWit transaction, {fee} sat operator fee')
                # Trigger a different tip at the same height with a replacement block.
                node('invalidateblock', digest2)
                replacement = node('generatetoaddress', 1, addresses[2])[0]
                while True:
                    clean = miner.job()
                    if ''.join(reversed([clean[1][i:i+8] for i in range(0, 64, 8)])) == replacement:
                        assert clean[-1]
                        break
            with Miner(listen) as bad:
                assert bad.request('authorize', ['invalid'])['error'][0] == 25
                bad.request('subscribe', [])
                assert bad.request('authorize', ['1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa'])['error'][0] == 24
            assert proc.poll() is None
            print('PASS reorganization, clean job, network and authorization checks')
        if args.outage:
            replay(root, cmd, env, process, eventually)
        with process(cmd, root/'restart.log', env) as restarted:
            eventually(lambda:web(api,'/api/v1/pool')['storage_ok'],25)
            assert web(api,'/api/v1/pool')['connected']==0
            assert web(api,'/api/v1/pool')['active_workers']==0
            assert len(web(api,'/api/v1/blocks'))==2
            assert web(api,primary+'/workers')==[]
            if args.profile=='server':
                check_reader_isolation(env['POOL_STORAGE_POSTGRES'],api,primary,web,eventually)
            for period,span in [('1h',60),('24h',600),('7d',3600),('30d',3600),('1y',86400)]:
                history = web(api,primary+'/hashrate?range='+period)
                assert history['span']==span and history['best']>0, history
                assert sum(p[2] for p in history['points'])==1, history
                assert abs(sum(p[1] for p in history['points'])*span-earned[0]/1e6*(2**32))<1, history
                page = web(api,primary+'/history?range='+period)
                assert page['span']==span and page['duration']==history['duration']
                assert not page['more'] and page['offset']==0
                item, = page['workers']
                assert item['accepted']==1 and item['worker']=='one', item
                assert item['credited_micro']==str(earned[0]), item
                assert abs(item['best']/history['best']-1)<1e-10, item
                assert item['last_bucket']==history['points'][0][0]>=page['start']
            assert web(api,primary+'/history?offset=1')['workers']==[]
            assert web(api,'/api/v1/hashrate')['best']>0
            assert restarted.poll() is None
            print('PASS disconnected worker history, exact credit and best difficulty across all chart periods')
        if args.profile == "server":
            verify_postgres(node, env['POOL_STORAGE_POSTGRES'], [digest, digest2])
        # Prove the audit only uses stored metadata, with an unreachable RPC URL.
        offline = dict(env, POOL_BITCOIN_RPC_URL=f'http://127.0.0.1:{ports(1)[0]}')
        def audit(address, *options):
            raw = subprocess.check_output([server,'audit',address,'--config',str(path),*options],
                                          env=offline,text=True)
            return [json.loads(line) for line in raw.splitlines()]
        for i,(worker,blockhash,units) in enumerate([('one',digest,16000000),('two',digest2,4000000)]):
            row,summary = audit(addresses[i],'--worker',worker,'--show-shares')
            assert row['share']['hash']==blockhash
            assert sha256d(bytes.fromhex(row['header']))[::-1].hex()==blockhash
            assert row['share']['assigned']==units and row['share']['credited']==earned[i]
            assert summary==dict(verified=1,credited_micro=str(earned[i]))
            at = row['share']['at_us']//1000000
            assert audit(addresses[i],'--session',row['share']['miner']['session'],
                         '--from',str(at),'--to',str(at+1))==[summary]
            assert audit(addresses[i],'--worker',"missing' OR 1=1")[0]['verified']==0
            assert audit(addresses[i],'--to',str(at))[0]['verified']==0
        print('PASS offline header audit, difficulty totals, worker, session and time filters')
        with sqlite3.connect(root / "stats.db") as db:
            assert db.execute("PRAGMA journal_mode").fetchone()[0] == 'wal'
            assert db.execute("SELECT count(*) FROM blocks").fetchone()[0] == 2
            if args.profile == "standalone":
                assert db.execute("SELECT count(*) FROM accepted").fetchone()[0] == 2
                assert db.execute("SELECT SUM(credits) FROM history WHERE span=60").fetchone()[0] == sum(earned)
                assert db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 2
                verify_sqlite(node, db)
                print('PASS SQLite restart state, per-job credited work, best records and found blocks')
                db.execute("UPDATE accepted SET data=json_set(data,'$.nonce','deadbeef')")
                db.commit()
                damaged = subprocess.run([server,'audit',addresses[0],'--config',str(path)],
                                         env=offline,capture_output=True)
                assert damaged.returncode==1 and b'verification' in damaged.stderr


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', default='build/public-pool')
    parser.add_argument('--profile', choices=['server', 'standalone'], default='standalone')
    parser.add_argument('--outage', action='store_true')
    parser.add_argument('--zmq', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pool-regtest-') as temp:
        run(args, Path(temp))
