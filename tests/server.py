#!/usr/bin/env python3
"""Run server-mode integration tests against a new, private TimescaleDB."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time

import psycopg2

from core_fixture import Core, display
from miner import base58
from regtest import eventually, ports, process, web
from timescale_fixture import cluster, DATABASE

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def temporary_database():
    with tempfile.TemporaryDirectory(prefix='pp-regtest-') as tmp:
        with cluster(Path(tmp)) as (c,env):
            c.execute('CREATE ROLE pool LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION')
            c.execute('GRANT CONNECT, TEMPORARY ON DATABASE '+DATABASE+' TO pool')
            c.execute('GRANT USAGE, CREATE ON SCHEMA public TO pool')
            env.update(PGUSER='pool',POOL_STORAGE_POSTGRES='dbname='+DATABASE)
            yield env


@contextmanager
def docker_database():
    # Bind only an ephemeral loopback port. Use the same restricted role and
    # database initialization script as the distributed server example.
    name = 'pp-regtest-'+secrets.token_hex(8)
    env = {k:v for k,v in os.environ.items() if not k.startswith(('PG','POOL_','POSTGRES_'))}
    secret = secrets.token_hex(32)
    with tempfile.NamedTemporaryFile(mode='w',prefix='pp-creds-') as credentials:
        credentials.write(f'POSTGRES_PASSWORD={secrets.token_hex(32)}\nPOOL_DB_PASSWORD={secret}\n')
        credentials.flush()
        cmd = ['docker','run','-d','--rm','--name',name,'-p','127.0.0.1::5432',
               '--env-file',credentials.name,'-e','POSTGRES_DB=pool','-e','TIMESCALEDB_TELEMETRY=off',
               '-v',f'{ROOT}/deploy/init-pool.sh:/docker-entrypoint-initdb.d/010_pool.sh:ro',
               'timescale/timescaledb:2.32.3-pg16','postgres','-c','max_worker_processes=28',
               '-c','timescaledb.max_background_workers=16']
        subprocess.run(cmd,env=env,check=True,stdout=subprocess.DEVNULL)
    try:
        endpoint = subprocess.check_output(['docker','port',name,'5432/tcp'],env=env,text=True).strip()
        host,port = endpoint.split(':')
        if host!='127.0.0.1' or not port.isdigit():
            raise RuntimeError('Expected a private Docker port')
        def ready():
            try:
                conn = psycopg2.connect(host=host,port=port,user='pool',password=secret,
                                        dbname='pool',connect_timeout=3)
                conn.close()
                return True
            except psycopg2.OperationalError:
                return False
        eventually(ready,60)
        env.update(POOL_STORAGE_POSTGRES='dbname=pool',PGHOST=host,PGUSER='pool',
                   PGPASSWORD=secret,PGPORT=port)
        yield env
    finally:
        subprocess.run(['docker','stop',name],env=env,check=sys.exc_info()[0] is None,stdout=subprocess.DEVNULL)


def wide_work(env):
    """Replay synthetic accounting rows only in this test's disposable cluster.

    The real regtest blocks in blocks.py prove delivery with zero credit.
    This covers full positive credits without pretending to mine such hashes.
    """
    rpc = Core(1)
    with tempfile.TemporaryDirectory(prefix='pp-wide-') as tmp, rpc.run():
        root = Path(tmp)
        port, api = ports(2)
        cfg = rpc.config(root, port, api)
        cmd = [ROOT/'build/public-pool','--config',cfg]
        runtime = {**env, 'POOL_PROFILE':'server','POOL_STRATUM_WORKERS':'2'}
        address = base58(212)
        name = 'worker "wide" & \'quoted\''
        route = '/api/v1/miners/'+address
        when = int(time.time())-2
        origin = secrets.randbits(62) + 1
        miner = dict(address=address, worker=name, session=f'{origin}-12345678', extra1='12345678',
                     agent='wide-storage-test', started=when, tls=False)
        high = (65535 << 208) * 10**6
        credits = [2**63-1, 2**63, 2**64+1, 50*10**24+1, high, high, 0]
        rows = [dict(miner=miner, at_us=when*10**6+i, job='1', template_id=f'{origin}-1',
                     assigned=n or high, credited=n, actual=(n or 1)/10**6,
                     hash=display(i+700), nonce=f'{i:08x}', extra2='00'*8, version='20000000',
                     ntime=f'{when:08x}', candidate=(n==0)) for i,n in enumerate(credits)]
        # Use the legacy JSON entry point, which converts the entire mixed
        # batch into the same binary COPY format as the current writer.
        envelope = json.dumps(dict(origin=origin, sequence=1, templates=[], blocks=[], shares=rows))
        with process(cmd,root/'wide.log',runtime):
            eventually(lambda:web(api,'/api/v1/pool')['storage_ok'],30)
            with sqlite3.connect(root/'pool.db') as journal:
                journal.executemany('INSERT INTO outbox(data) VALUES(?)', [(envelope,), (envelope,)])
            for interval in ['1h','24h','7d','1y']:
                path = route+'/history?range='+interval
                workers = eventually(lambda:web(api,path)['workers'],20)
                assert len(workers)==1 and workers[0]['worker']==name, workers
                assert workers[0]['accepted']==len(rows), workers
                assert workers[0]['credited_micro']==str(sum(credits)), workers
                assert workers[0]['best']==high/10**6, workers
                chart = web(api,route+'/hashrate?range='+interval)
                points = chart['points']
                assert sum(p[2] for p in points)==len(rows)
                assert abs(sum(p[1] for p in points)/(sum(credits)*4294.967296/chart['span'])-1) < 1e-12
        with sqlite3.connect(root/'pool.db') as journal:
            assert journal.execute('SELECT count(*) FROM outbox').fetchone()==(0,)
        print('PASS mixed signed, unsigned, 50-exadiff and target-one positive credits with duplicate replay')


def run(docker):
    with (docker_database() if docker else temporary_database()) as env:
        commands = [['regtest.py','--zmq','--profile','server'],
                    ['regtest.py','--zmq','--profile','server','--outage'],
                    ['shares.py','--server'],['local_storage.py','--server'],
                    ['blocks.py','--server','--transactions','64']]
        if list((ROOT/'build').glob('libpool-tip.*')):
            commands.append(['ipc.py','--server'])
        if list((ROOT/'build').glob('libpool_sv2.*')):
            commands.extend([['sv2.py','--server','--transactions','64'],['sv2_shares.py','--server']])
        for command in commands:
            subprocess.run([sys.executable,ROOT/'tests'/command[0],*command[1:]],env=env,
                           cwd=ROOT,check=True)
        wide_work(env)
        print('PASS private server tests under a non-superuser role')
    with (docker_database() if docker else temporary_database()) as clean:
        subprocess.run([sys.executable,ROOT/'tests/high_scores.py','--server'],env=clean,cwd=ROOT,check=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--docker',action='store_true',help='use a temporary container instead of local PostgreSQL binaries')
    run(p.parse_args().docker)
