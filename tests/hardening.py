#!/usr/bin/env python3
"""Boundary and encoding checks against the private local Core fixture only."""
import argparse
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile

from core_fixture import Core
from miner import Miner, base58
from regtest import eventually, ports, process, web

ONE = 65535 << 208
SCALE = 10**6
EXA = 50 * 10**18
ADDRESS = base58(114)
WORKER = "bench ' \" <b>北</b> & \\"
AGENT = "Miner/1.0 ' \" <rack> & \\"


def cli_checks(binary, cfg, env):
    original = cfg.read_text()

    def check(text=original, ok=False, **extra):
        cfg.write_text(text)
        p = subprocess.run([binary, 'check-config', '--config', str(cfg)],
                           timeout=5, capture_output=True, env={**env, **extra})
        assert p.returncode == (0 if ok else 2), (p.returncode, p.stderr[:200])
        assert b'private-marker' not in p.stderr and b'\x1b' not in p.stderr

    for d in [str(EXA), str(ONE), f'{EXA}.000001', '5e19', '1.9E+46']:
        check(POOL_STRATUM_START_DIFFICULTY=d, ok=True)
    for d in [str(ONE+1), f'{ONE}.00000001', '1e-500', '1e999999999999999999999',
              '1e18446744073709551616', '0x10', 'NaN', '1\ntest', '0'*4097]:
        check(POOL_STRATUM_START_DIFFICULTY=d)
    for key, value in [
        ('POOL_BITCOIN_USER', 'user:pass'), ('POOL_BITCOIN_PASSWORD', 'private-marker\nline'),
        ('POOL_BITCOIN_RPC_URL', 'file:///tmp/invalid'), ('POOL_BITCOIN_RPC_URL', 'http://a@b/'),
        ('POOL_STRATUM_LISTEN', '127.0.0.1:18446744073709551617'),
        ('POOL_STORAGE_RAW_DAYS', '18446744073709551617'),
        ('POOL_OPERATOR_FEE_BASIS_POINTS', '-1'), ('POOL_WEB_LISTEN', '[::1]:65536'),
        ('POOL_WEB_DIAGNOSTICS', 'invalid'),
    ]:
        check(**{key: value})
    for bad in ['[unknown]\n', '"storage.path"="other"\n', '"a\\u001bprivate-marker"="x"\n',
                'network="regtest"\n']:
        check(bad+original)
    cfg.write_bytes(b'#'*(1024*1024+1))
    p = subprocess.run([binary,'check-config','--config',str(cfg)], env=env, capture_output=True, timeout=5)
    assert p.returncode == 1
    check(ok=True)
    print('PASS bounded configuration and environment, unambiguous keys, exact decimal limits')


def raw_http(api, request):
    with socket.create_connection(('127.0.0.1', api), timeout=3) as sock:
        sock.sendall(request)
        response = bytearray()
        try:
            while data := sock.recv(8192):
                response.extend(data)
        except ConnectionResetError:
            pass
    return bytes(response)


def http_checks(api):
    head = b'GET /health/live HTTP/1.1\r\n'
    header = b'Host: localhost\r\n'
    good = head + header + b'\r\n'
    for data in [
        head + b'\r\n', head + header + header + b'\r\n',
        head + b'Host: [::1]:99999\r\n\r\n', head + b'Host: localhost:18446744073709551617\r\n\r\n',
        head + b'Host: a\x00b\r\n\r\n', head + b'Host: a\xffb\r\n\r\n',
        head + header + b'Content-Length: 1\r\n\r\nx',
        head + header + b'Content-Length: 0\r\nContent-length: 0\r\n\r\n',
        head + header + b'Transfer-Encoding: chunked\r\n\r\n',
        head + header + b' Folded: test\r\n\r\n',
        head + header + b'X: a\x1bb\r\n\r\n',
        head + header + b'X: v\r\n'*64 + b'\r\n',
        good + good, good.replace(b'GET', b'POST'), good.replace(b'1.1', b'2.0'),
    ]:
        result = raw_http(api, data)
        assert result.startswith(b'HTTP/1.1 400 ') and result.count(b'HTTP/') == 1, result[:200]
    for bad in ['/?', '/.hidden', '//health/live', '/%61pp.js', '/api/v1/pool?x=1',
                '/api/v1/hashrate?range=1h&range=7d', '/api/v1/hashrate?range=1h&',
                '/api/v1/hashrate?range=2h', '/api/v1/blocks?before=abc',
                f'/api/v1/miners/{ADDRESS}?offset=18446744073709551616',
                f'/api/v1/miners/{ADDRESS}?offset=-1', '/api/v1/miners/invalid']:
        result = raw_http(api, good.replace(b'/health/live', bad.encode()))
        assert result.startswith(b'HTTP/1.1 400 '), (bad, result[:100])
    assert not raw_http(api, head + header + b'X: ' + b'x'*8200 + b'\r\n\r\n')
    for request in (good, b'GET /health/live HTTP/1.0\r\n\r\n'):
        result = raw_http(api, request)
        assert result.startswith(b'HTTP/1.1 200 ') and b'Content-Security-Policy:' in result
        assert json.loads(result.partition(b'\r\n\r\n')[2]) == {'live': True}
    print('PASS HTTP framing, duplicate parameters, overflow, oversized headers and valid follow-up GET')

def request(peer, data):
    peer.conn.sendall(data + b'\r\n')
    return json.loads(peer.file.readline())


def framing_checks(port):
    valid = b'{"id":1,"method":"mining.subscribe","params":[]}'
    for invalid in [
        valid + b'{}', valid[:-1] + b',"extra":null}', valid.replace(b'1,', b'1,"id":2,'),
        valid[:-1] + b',"\\u006dethod":"mining.authorize"}',
        valid.replace(b'[]', b'['*9+b']'*9), valid.replace(b'[]', b'["\xff"]'),
        valid.replace(b'1,', b'9223372036854775808,'), valid.replace(b'1,', b'1.5,'),
        valid.replace(b'1,', b'null,'), valid.replace(b'1,', b'"\\ud800",'),
        valid.replace(b'1,', b'"\\n",'), valid.replace(b'1,', b'"' + b'a'*129 + b'",'),
    ]:
        with Miner(port) as peer:
            reply = request(peer, invalid)
            assert reply['id'] is None and reply['error'][0] == 20, reply
            assert request(peer, valid)['result'][2] == 8
    with Miner(port) as peer:
        # A quoted identifier can only produce one valid JSON response.
        key = 'quoted "id" \\ 北 <test>'
        data = json.dumps(dict(id=key, method='mining.subscribe', params=[AGENT])).encode()
        reply = request(peer, data)
        assert reply['id'] == key and reply['result'][2] == 8
        assert peer.request('extranonce.subscribe', [])['result'] is True
    with Miner(port) as peer:
        for _ in range(3):
            assert request(peer, b'{')['error'][0] == 20
        peer.conn.sendall(b'{\n')
        assert not peer.file.readline()
    with Miner(port) as peer:
        assert request(peer, valid.ljust(8191))['result'][2] == 8
    with Miner(port) as peer:
        peer.conn.sendall(b' '*8193+b'\n')
        assert not peer.file.readline()
    print('PASS exact ID encoding, escaped duplicates, invalid UTF-8, nesting, frame and error limits')


def miner_checks(port, api, core):
    for units in (EXA, ONE):
        with Miner(port) as peer:
            peer.start(f'd={units}')
            assert peer.difficulty == units
    with Miner(port) as peer:
        for params in [[], ['wrong'], [0], [1,2], [False], [-1], [ONE+1]]:
            assert peer.request('suggest_difficulty', params)['error'][0] == 20
        for raw in ['0.00000099999','1e+9999999999999999999999','1e-500',str(ONE)+'.0000001']:
            data = b'{"id":9,"method":"mining.suggest_difficulty","params":['+raw.encode()+b']}'
            assert request(peer,data)['error'][0] == 20
        assert request(peer, b'{"id":10,"method":"mining.suggest_difficulty","params":[1.2e26]}')['result']
        peer.start()
        assert peer.difficulty == 12 * 10**25
    with Miner(port, f'{ADDRESS}.{WORKER}') as peer:
        for params in [[True], ['a'*257], ['bad\nname'], ['bad\u202ename'], ['a','b','c']]:
            assert peer.request('subscribe', params)['error'][0] == 20
        peer.extra1 = peer.request('subscribe', [AGENT, 'old'])['result'][1]
        cfg = [['version-rolling'], {'version-rolling.mask': '1fffe000'}]
        assert peer.request('configure',cfg)['result']['version-rolling']
        for params in [
            [], [[],[]], [['version-rolling']*2, {}], [['version-rolling','x\n'],{'version-rolling.mask':'00000000'}],
            [['version-rolling'],{'version-rolling.min-bit-count':33}],
            [['version-rolling'],{'version-rolling.mask':'_'*8}], [['x']*17, {}],
            [['version-rolling'], {str(i):i for i in range(33)}],
        ]:
            assert peer.request('configure',params)['error'][0] == 20
        assert request(peer,br'{"id":1,"method":"mining.configure","params":[["x"],{"a":1,"\u0061":2}]}')['error']
        for params in [
            [peer.login, False], [peer.login, 'x', 'x'], [peer.login, 'x'*65], [peer.login,'d=1,d=2'],
            [peer.login, 'd=0'], [peer.login, f'd={ONE+1}'], [peer.login, 'd=1e99'], [peer.login,'d=inf'],
            [ADDRESS+'.'], [ADDRESS+'.a.b'], [ADDRESS+'.a\u0000b'], [ADDRESS+'.\u202eabc'], [ADDRESS+'.'+'北'*22],
        ]:
            assert peer.request('authorize',params)['error'][0] in (20,24)
        assert peer.request('authorize',[peer.login,'x'])['result']
        job = peer.job()
        assert peer.difficulty == EXA
        proof, digest = peer.solve(job)
        for broken in [proof[:4], proof+['extra'], ['wrong']+proof[1:],
                       proof[:2]+['0'*15]+proof[3:], proof[:3]+['0'*9]+proof[4:],
                       proof[:4]+['zzzzzzzz'], proof[:5]+['80000000'], proof[:5]+[None]]:
            assert peer.request('submit',broken)['error'][0] == 20
        assert not core.submissions
        assert peer.request('submit',proof)['result']
        assert peer.request('submit',proof)['error'][0] == 22
        eventually(lambda:core.submissions)
        assert len(core.submissions)==1 and core.submissions[0][0]==digest
        route = '/api/v1/miners/'+ADDRESS
        eventually(lambda:web(api,route)['accepted']==1)
        def reasons():
            d = web(api,'/api/v1/diagnostics')
            return d if d['rejections']['duplicate'] == 1 else None
        d = eventually(reasons)
        failures = d['auth_failures']
        assert failures['login'] == 1 and failures['worker'] == 4 and failures['password'] == 3, failures
        assert failures['difficulty'] == 5 and sum(failures.values()) == d['sessions']['failed_authorizations']
        assert d['invalid_shares'] == dict(parameters=2,login=1,job_id=0,extranonce=1,ntime=1,nonce=1,
                                            version=2,history_limit=0,internal=0), d['invalid_shares']
        assert d['rejections']['invalid'] == sum(d['invalid_shares'].values())
        assert d['first_shares']['under_15s'] == 1
        row = web(api,route)['workers'][0]
        assert row['worker']==WORKER and row['agent']==AGENT
        assert row['difficulty_micro']==str(EXA*SCALE+1) and row['hashrate']==0
        return digest


def network_checks(core, api):
    for bits in ['145e7225','13012345','01020000','01010000']:
        target = int(bits[2:],16)
        size = int(bits[:2],16)
        target = target << (8*(size-3)) if size>3 else target >> (8*(3-size))
        core.extra = dict(bits=bits,target=f'{target:064x}')
        tip = core.publish()
        eventually(lambda: web(api,'/api/v1/network')['prevhash']==tip)
        n = web(api,'/api/v1/network')
        assert n['bits']==bits and n['target']==f'{target:064x}'
        assert int(n['difficulty_micro']) == (ONE*SCALE)//target
        assert math.isclose(n['difficulty'], ONE/target, rel_tol=1e-14) and n['difficulty']>=EXA
    core.extra.clear()
    tip = core.publish()
    eventually(lambda: web(api,'/api/v1/network')['prevhash']==tip)
    print('PASS synthetic network targets from 50 exadiff through one, including exact API values')


def test(binary, root):
    env = {k:v for k,v in os.environ.items() if not k.startswith('POOL_')}
    port, api = ports(2)
    core = Core(1)
    with core.run():
        cfg = core.config(root, port, api)
        cli_checks(binary, cfg, env)
        cfg.write_text(cfg.read_text().replace('[stratum]', '[stratum]\nstart_difficulty=5.0000000000000000000000001e19') + 'raw_days=7\n')
        log = root / 'pool.log'
        with process([binary,'--config',str(cfg)],root/'public.log',{**env, 'POOL_WEB_DIAGNOSTICS':'disabled'}):
            eventually(lambda:web(api,'/health/ready')['ready'])
            assert 'diagnostic' not in web(api,'/').lower()
            assert 'diagnostic' not in web(api,'/app.js').lower()
            assert web(api,'/api/v1/pool')['online']
            for path in ('/api/v1/diagnostics', '/diagnostics.js', '/diagnostics'):
                req = f'GET {path} HTTP/1.1\r\nHost: localhost\r\nX-Forwarded-For: 127.0.0.1\r\n\r\n'
                result = raw_http(api, req.encode())
                assert result.startswith(b'HTTP/1.1 404 '), (path, result[:100])
            print('PASS disabled diagnostics omit the operator view, script and API')
        with process([binary,'--config',str(cfg)],log,env):
            eventually(lambda:web(api,'/health/ready')['ready'])
            assert 'id="diagnosticsLink"' in web(api,'/')
            assert 'function showDiagnostics' in web(api,'/diagnostics.js')
            http_checks(api)
            framing_checks(port)
            digest = miner_checks(port,api,core)
            network_checks(core,api)
            assert web(api,'/health/ready')['ready']
            summary = web(api,'/api/v1/pool')
            assert summary['missed_block_writes']==summary['dispatch_errors']==summary['queued_candidates']==0
    with sqlite3.connect(root/'pool.db') as db:
        row = json.loads(db.execute('SELECT data FROM accepted WHERE hash=?',(digest,)).fetchone()[0])
        assert row['miner']['worker']==WORKER and row['miner']['agent']==AGENT
        assert row['assigned']==EXA*SCALE+1 and row['credited']==0
    cmd = [binary,'audit',ADDRESS,'--worker',WORKER,'--config',str(cfg),'--show-shares']
    data, summary = [json.loads(line) for line in subprocess.check_output(cmd,env=env).splitlines()]
    assert data['share']['hash']==digest and summary==dict(verified=1,credited_micro='0')
    assert data['assigned_micro']==str(EXA*SCALE+1) and data['credited_micro']=='0'
    assert WORKER not in log.read_text() and AGENT not in log.read_text()
    print('PASS V1 state after invalid options, login and submits, exact valid solution, literal worker names and audit')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--binary',default='build/public-pool')
    with tempfile.TemporaryDirectory(prefix='pp-input-') as temp:
        test(p.parse_args().binary,Path(temp))
