"""A fresh, socket-only TimescaleDB cluster for server and retention tests."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys

import psycopg2

DATABASE = 'pp_ephemeral_history'


@contextmanager
def cluster(root):
    """A temporary cluster with normal WAL and fsync, never accepting TCP connections."""
    binaries = Path(subprocess.check_output(['pg_config','--bindir'],text=True).strip())
    data = root/'db'
    log = root/'postgres.log'
    env = {k:v for k,v in os.environ.items() if not k.startswith(('PG','POOL_'))}
    env.update(PGHOST=str(root), PGUSER='pp_test', PGPORT='5432')
    subprocess.run([binaries/'initdb','-D',data,'--no-locale','-E','UTF8','--auth=trust',
                    '--username=pp_test'], stdout=subprocess.DEVNULL, env=env, check=True)
    with (data/'postgresql.conf').open('a') as f:
        f.write(f"""
listen_addresses = ''
unix_socket_directories = '{str(root).replace("'", "''")}'
shared_preload_libraries = 'timescaledb'
timescaledb.telemetry_level = off
timescaledb.max_background_workers = 8
max_worker_processes = 16
max_parallel_workers = 4
max_parallel_workers_per_gather = 2
shared_buffers = '256MB'
work_mem = '64MB'
maintenance_work_mem = '128MB'
max_wal_size = '512MB'
min_wal_size = '128MB'
jit = off
timezone = 'UTC'
""")
    pg = [binaries/'pg_ctl','-D',data,'-w','-t','60']
    subprocess.run([*pg,'-l',log,'start'],stdout=subprocess.DEVNULL,env=env,check=True)
    try:
        subprocess.run([binaries/'createdb',DATABASE],env=env,check=True)
        conn = psycopg2.connect(host=str(root),dbname=DATABASE,user='pp_test',port=5432)
        try:
            conn.autocommit = True
            with conn.cursor() as c:
                c.execute('CREATE EXTENSION timescaledb')
                yield c, env
        finally:
            conn.close()
    except BaseException:
        print(log.read_text()[-1400:],file=sys.stderr)
        raise
    finally:
        subprocess.run([*pg,'-m','fast','stop'],stdout=subprocess.DEVNULL,env=env,check=True)
