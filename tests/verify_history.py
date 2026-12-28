"""Verify a journal replay using the stored rows, independent of the pool."""
from decimal import Decimal
import json
import sqlite3
import struct
import time
from concurrent.futures import ThreadPoolExecutor

from miner import sha256d, credit as earned


def reconstruct(node, session_extra, address, row, recipe):
    # Use Core as the address-script oracle, including taproot.
    script = bytes.fromhex(node('validateaddress', address)['scriptPubKey'])
    reward = recipe['reward']
    sats = reward * recipe['bps'] // 10000
    outputs = [(reward - sats, script)]
    if sats:
        outputs.append((sats, bytes.fromhex(recipe['fee'])))
    if recipe['commitment']:
        outputs.append((0, bytes.fromhex(recipe['commitment'])))
    tx = bytes.fromhex(recipe['first'] + session_extra + row['extra2'] + 'ffffffff')
    tx += bytes([len(outputs)])
    for amount, script in outputs:
        tx += struct.pack('<QB', amount, len(script)) + script
    root = sha256d(tx + bytes(4))
    for sibling in recipe['branch']:
        root = sha256d(root + bytes.fromhex(sibling))
    h = bytes.fromhex(row['version'])[::-1] + bytes.fromhex(recipe['prev']) + root
    h += struct.pack('<III', int(row['ntime'], 16), recipe['bits'], int(row['nonce'], 16))
    assert len(h) == 80
    assert sha256d(h)[::-1].hex() == row['hash']


def verify_sqlite(node, db):
    for (data,) in db.execute('SELECT data FROM accepted'):
        row = json.loads(data)
        recipe, = db.execute('SELECT data FROM templates WHERE id=?', (row['template_id'],)).fetchone()
        reconstruct(node, row['miner']['extra1'], row['miner']['address'], row, json.loads(recipe))


def verify_postgres(node, dsn, hashes):
    import psycopg2
    with psycopg2.connect(dsn) as pg, pg.cursor() as c:
        c.execute("""
          SELECT s.extra1,a.address,t.recipe,f.credited,f.worker_id,
                 encode(f.hash,'hex'),encode(f.extra2,'hex'),encode(f.version,'hex'),
                 encode(f.ntime,'hex'),encode(f.nonce,'hex'),coalesce(f.assigned,f.credited)
          FROM pp_shares f JOIN pp_sessions s ON s.id=f.session_id
          JOIN pp_addresses a ON a.id=f.address_id JOIN pp_templates t ON t.id=f.template_id
          WHERE f.accepted_at > now()-interval '1 hour' AND encode(f.hash,'hex')=ANY(%s)
        """, (hashes,))
        rows = c.fetchall()
        assert len(rows) == 2, rows
        assert sum(row[-1] for row in rows) == 20000000
        for extra1, address, recipe, credit, worker, digest, extra2, version, ts, nonce, assigned in rows:
            assert credit==earned(digest,assigned)
            reconstruct(node, extra1, address, dict(extra2=extra2, hash=digest, version=version,
                                                    ntime=ts, nonce=nonce), recipe)
            for table in ('pp_1m', 'pp_10m', 'pp_1h', 'pp_1d'):
                c.execute(f'SELECT sum(credits) FROM {table} WHERE worker_id=%s', (worker,))
                assert c.fetchone()[0] == Decimal(credit), table
        c.execute('SELECT count(*) FROM pp_blocks WHERE hash=ANY(%s)', (hashes,))
        assert c.fetchone()[0] == 2
    print('PASS TimescaleDB per-worker reconstruction and all four aggregate resolutions')


def check_reader_isolation(dsn, api, primary, web, eventually):
    """Block one chart query in a disposable DB and exercise the live web loop."""
    import psycopg2
    with psycopg2.connect(dsn) as pg, pg.cursor() as c, ThreadPoolExecutor(max_workers=1) as clients:
        c.execute("SET LOCAL lock_timeout='3s'")
        c.execute('LOCK TABLE pp_records IN ACCESS EXCLUSIVE MODE')
        report = clients.submit(web,api,primary+'/hashrate?range=1h')

        def blocked():
            c.execute('SELECT pg_stat_clear_snapshot()')
            c.execute("""SELECT 1 FROM pg_stat_activity
                        WHERE pid<>pg_backend_pid() AND datname=current_database()
                        AND pg_backend_pid()=ANY(pg_blocking_pids(pid))
                        AND query LIKE 'SELECT COALESCE(MAX(best)%'""")
            return bool(c.fetchone())
        try:
            eventually(blocked,2)
            start = time.monotonic()
            assert web(api,'/health/live')['live']
            assert web(api,'/health/ready')['ready']
            assert web(api,'/api/v1/pool')['storage_ok']
            assert time.monotonic()-start<1 and not report.done()
        finally:
            pg.rollback()
        assert report.result()['best']>0
    print('PASS live API and health checks while PostgreSQL blocks a chart query')


def replay(root, cmd, env, process, eventually):
    path = root / 'stats.db'
    with sqlite3.connect(path) as db:
        payloads = db.execute('SELECT data,payload FROM outbox ORDER BY seq').fetchall()
        assert sum(json.loads(p[0])['count'] for p in payloads) == 2
        assert db.execute('SELECT batches,shares FROM journal_stats').fetchone()==(len(payloads),2)
        assert db.execute('SELECT count(*) FROM blocks').fetchone()[0] == 2

    def drained():
        with sqlite3.connect(path) as db:
            return db.execute('SELECT batches,shares FROM journal_stats').fetchone()==(0,0) and db.execute('SELECT count(*) FROM outbox').fetchone()[0] == 0

    with process(cmd, root / 'replay.log', env) as proc:
        eventually(drained, 25)
        # Simulate lost COMMIT acknowledgement after a crash.
        with sqlite3.connect(path) as db:
            db.executemany('INSERT INTO outbox(data,payload) VALUES(?,?)', payloads)
        eventually(drained)
        assert proc.poll() is None
    print('PASS mining with unreachable PostgreSQL, recovery and duplicate delivery')
