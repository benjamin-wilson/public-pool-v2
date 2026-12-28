#!/usr/bin/env python3
"""Prove retention, compression and delayed replay on a private TimescaleDB."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import tempfile

from timescale_fixture import cluster

ROOT = Path(__file__).resolve().parents[1]
WORKERS = 12
CREDIT = 123456000000


def build_fixture(work):
    """Compile a temporary entry point with the same storage code as the pool."""
    for name in ('package.blood', 'package.lock'):
        shutil.copyfile(ROOT/name, work/name)
    for name in ('src', 'native', 'vendor'):
        shutil.copytree(ROOT/name, work/name, ignore=shutil.ignore_patterns('target', '__pycache__'))
    shutil.copyfile(ROOT/'tests/fixtures/retention.blood', work/'src/main.blood')
    binary = work/'retention'
    compiler = os.environ.get('BLOOD', str(ROOT/'.tools/bin/blood'))
    subprocess.run([compiler,'--frozen','build','--release','-o',binary],cwd=work,check=True)
    return binary


def scalar(c, query):
    c.execute(query)
    return c.fetchone()[0]


def original_copy(data, payload):
    """Rebuild the old 18-column journal layout for a qualifying batch."""
    meta = json.loads(data)
    assert meta['copy'] == 2
    meta['copy'] = 1
    del meta['origin'], meta['sequence']
    old = bytearray()
    pos = 0
    for _ in range(meta['count']):
        assert struct.unpack_from('>H', payload, pos) == (19,)
        old.extend(struct.pack('>H', 18))
        pos += 2
        start = pos
        for _ in range(18):
            n, = struct.unpack_from('>i', payload, pos)
            assert n >= 0
            pos += 4 + n
        old.extend(payload[start:pos])
        assert struct.unpack_from('>i', payload, pos) == (-1,)
        pos += 4
    assert pos == len(payload)
    return json.dumps(meta), bytes(old)


def verify(c, tables, since, n):
    for name in tables:
        count, credit, field = ('count(*)','credited','accepted_at') if name == 'pp_shares' else (
            'sum(shares)','credits','bucket')
        c.execute(f'SELECT {count},sum({credit}) FROM {name} WHERE {field}>=%s AND {field}<%s',
                  (since, since+timedelta(days=1)))
        assert c.fetchone() == (n*WORKERS,n*WORKERS*CREDIT), name
    c.execute("""SELECT span,sum(shares),sum(credits) FROM pp_pool_history
                 WHERE bucket>=%s AND bucket<%s GROUP BY span ORDER BY span""",
              (since,since+timedelta(days=1)))
    assert c.fetchall()==[(span,n*WORKERS,n*WORKERS*CREDIT) for span in (60,600,3600,86400)]


def test(binary,root):
    with cluster(root) as (c,env):
        today = datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)

        def write(days,offset,n):
            since = today-timedelta(days=days)
            subprocess.run([binary,str(int(since.timestamp())),str(offset),str(n)],
                           cwd=root,env=env,check=True)
            return since

        write(18,0,0)
        c.execute("SELECT alter_job(job_id,scheduled=>false) FROM timescaledb_information.jobs WHERE job_id>=1000")
        c.execute("""
            SELECT j.job_id,j.proc_name,COALESCE(v.view_name,j.hypertable_name),j.config
            FROM timescaledb_information.jobs j
            LEFT JOIN timescaledb_information.continuous_aggregates v
            ON v.materialization_hypertable_name=j.hypertable_name
            WHERE j.job_id>=1000
        """)
        jobs = {(proc,table):(key,config) for key,proc,table,config in c.fetchall()}

        def run_job(proc,table):
            key,config = jobs[(proc,table)]
            c.execute('CALL run_job(%s)',(key,))

        def rollups():
            for name in ['pp_1m','pp_10m','pp_1h','pp_1d']:
                run_job('policy_refresh_continuous_aggregate',name)

        journal = root/'window.sqlite3'
        with sqlite3.connect(journal) as db:
            db.executescript("""
                CREATE TABLE saved_batch(data TEXT, payload BLOB);
                CREATE TRIGGER capture AFTER UPDATE OF payload ON outbox BEGIN
                    INSERT INTO saved_batch VALUES(new.data,new.payload);
                END;
            """)
        t = write(18,0,2)
        with sqlite3.connect(journal) as db:
            db.execute('DROP TRIGGER capture')
            assert db.execute('SELECT count(*) FROM saved_batch').fetchone()==(1,)
            old = original_copy(*db.execute('SELECT data,payload FROM saved_batch').fetchone())
            db.execute('INSERT INTO outbox(data,payload) VALUES(?,?)', old)
        write(18,0,0)
        with sqlite3.connect(journal) as db:
            assert db.execute('SELECT * FROM outbox').fetchone() is None
        for name in ['pp_1m','pp_10m','pp_1h','pp_1d']:
            c.execute('CALL refresh_continuous_aggregate(%s,%s::timestamptz,%s::timestamptz)',
                      (name,t,t+timedelta(days=1)))
        verify(c,['pp_shares','pp_1m','pp_10m','pp_1h','pp_1d'],t,2)
        print('PASS legacy binary COPY replay preserved raw work and all four rollups')
        run_job('policy_retention','pp_shares')
        assert scalar(c,'SELECT count(*) FROM pp_shares')==0
        with sqlite3.connect(journal) as db:
            db.execute('INSERT INTO outbox(data,payload) SELECT data,payload FROM saved_batch')
        write(18,0,0)
        with sqlite3.connect(journal) as db:
            assert db.execute('SELECT count(*) FROM outbox').fetchone()==(0,)
        assert scalar(c,'SELECT count(*) FROM pp_shares')==0
        verify(c,['pp_10m','pp_1h','pp_1d'],t,2)
        print('PASS replay after raw expiry does not resurrect shares or double count the pool chart')
        recent = write(2,0,3)
        rollups()
        verify(c,['pp_shares','pp_1m','pp_10m','pp_1h','pp_1d'],recent,3)
        verify(c,['pp_10m','pp_1h','pp_1d'],t,2)
        print('PASS raw retention preserves the longer aggregate history')
        run_job('policy_compression','pp_shares')
        assert scalar(c,"SELECT count(*) FROM timescaledb_information.chunks WHERE hypertable_name='pp_shares' AND is_compressed")==1
        write(2,3,2)
        write(2,3,2)
        older = write(9,0,5)
        rollups()
        verify(c,['pp_shares','pp_1m','pp_10m','pp_1h','pp_1d'],recent,5)
        verify(c,['pp_shares','pp_10m','pp_1h','pp_1d'],older,5)
        verify(c,['pp_10m','pp_1h','pp_1d'],t,2)
        assert scalar(c,'SELECT count(*) FROM pp_records')==WORKERS
        print('PASS compressed replay, duplicate delivery, 2-day and 9-day late work across rollups')

        # Separate synthetic rows exercise the numeric hypertable. They are
        # accounting fixtures only and never enter the proof validator.
        high = (65535 << 208)*10**6
        exa = 50*10**24+1

        def wide(days, sequence, units):
            at = int((today-timedelta(days=days)).timestamp())
            miner = dict(address='wide-fixture',worker='wide',session='wide-00000003',extra1='00000003',
                         agent='retention',started=at,tls=False)
            item = dict(miner=miner,at_us=at*10**6+sequence,job='1',template_id='wide-1',
                        credited=units,assigned=units,actual=units/10**6,hash=f'{sequence:064x}',
                        nonce='00000000',extra2='00'*8,version='20000000',ntime=f'{at:08x}',candidate=False)
            data = json.dumps(dict(origin=31415926,sequence=sequence,shares=[item],templates=[],blocks=[]))
            with sqlite3.connect(journal) as db:
                db.execute('INSERT INTO outbox(data) VALUES(?)',(data,))
            write(0,0,0)

        wide(18,1,exa)
        wide(2,2,high)
        run_job('policy_compression','pp_wide_shares')
        assert scalar(c,"""SELECT count(*) FROM timescaledb_information.chunks
                            WHERE hypertable_name='pp_wide_shares' AND is_compressed""")==2
        wide(2,3,exa)
        assert scalar(c,'SELECT sum(credited) FROM pp_wide_shares')==high+2*exa
        run_job('policy_retention','pp_wide_shares')
        wide(18,1,exa)
        assert scalar(c,'SELECT sum(credited) FROM pp_wide_shares')==high+exa
        assert scalar(c,"SELECT sum(credited) FROM pp_all_shares WHERE template_id='wide-1'")==high+exa
        c.execute('SELECT span,sum(credits),sum(shares) FROM pp_wide_history GROUP BY span ORDER BY span')
        assert c.fetchall()==[(span,high+2*exa,3) for span in (60,600,3600,86400)]
        print('PASS wide compression, late positive credits, raw expiry and duplicate replay at all resolutions')


if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=ROOT/'build') as work, tempfile.TemporaryDirectory(prefix='pp-history-') as tmp:
        test(build_fixture(Path(work)),Path(tmp))
