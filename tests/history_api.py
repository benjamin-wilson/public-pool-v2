#!/usr/bin/env python3
"""Exercise snapshot-only reporting after restart without requiring a browser."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from core_fixture import Core, display
from miner import base58
from regtest import eventually, ports, process, web


def test(binary, root):
    core = Core()
    listen, api = ports(2)
    env = {k: v for k, v in os.environ.items() if not k.startswith('POOL_')}
    address, other = base58(89), base58(90)
    route = '/api/v1/miners/' + address
    with core.run():
        cfg = core.config(root, listen, api)
        cmd = [binary, '--config', str(cfg)]
        with process(cmd, root/'initial.log', env):
            eventually(lambda: web(api, '/api/v1/pool')['storage_ok'])

        now = int(time.time())
        day = now // 86400 * 86400
        workers = sorted([f'farm-{n:03}' for n in range(100)] + ["<b>'quoted'</b>", 'other'])
        large = 5_000_000_000_000_888_888
        target_one = (65535 << 208) * 10**6
        wide = sqlite3.Binary(str(target_one).encode())
        with sqlite3.connect(root/'pool.db') as db:
            assert db.execute("SELECT count(*) FROM accepted").fetchone() == (0,)
            db.executemany('INSERT INTO history VALUES (86400,?,?,?,?,?,?)', (
                (day-d*86400, address, worker, large if i==0 else wide if i==1 else i*5, 200, 42+d)
                for i,worker in enumerate(workers) for d in range(2)))
            db.executemany('INSERT INTO history VALUES (86400,?,?,?,?,?,?)', [
                (day-370*86400,address,'excluded-old',13,7,7),
                (day+3*86400,address,'excluded-future',13,7,7),
                (day,other,'excluded-other',13,7,7),
            ])
            # Some blocks share a timestamp. Page order must agree with the live cache.
            candidates = [dict(hash=display(i), at=now-100+i//5, height=i,
                               address=address,worker='worker',reward=1,status='orphaned')
                          for i in range(219)]
            db.executemany('INSERT INTO blocks VALUES (?,?,?)', (
                (b['hash'], b['at'], json.dumps(b)) for b in candidates))

        with process(cmd, root/'restarted.log', env):
            eventually(lambda: web(api, '/api/v1/pool')['storage_ok'])
            assert not web(api, route)['connected']
            assert not web(api, route+'/history')['workers']
            items = []
            for offset in [0, 50, 100]:
                page = web(api, route+f'/history?range=1y&offset={offset}')
                assert page['offset'] == offset and page['more'] == (offset < 100)
                assert len(page['workers']) == min(50,len(workers)-offset)
                items.extend(page['workers'])
            assert [w['worker'] for w in items] == workers
            assert items[0]['credited_micro'] == str(large*2), items[0]
            assert items[1]['credited_micro'] == str(target_one*2), items[1]
            for i,w in enumerate(items[2:],2):
                assert w['credited_micro'] == str(i*10) and w['best'] == 43
                assert w['last_bucket'] == day and w['accepted'] == 400
            points = web(api,route+'/hashrate?range=1y')['points']
            assert [p[0] for p in points] == [day-86400,day]
            assert all(abs(p[1]/(target_one*4294.967296/86400)-1) < 1e-12 for p in points)
            assert sum(p[2] for p in points) == len(workers)*400
            assert web(api,route+'/history?range=1y&offset=102')['workers'] == []
            found = web(api, '/api/v1/blocks')
            for n in [100,200,219]:
                assert len(found) == n
                found.extend(web(api,'/api/v1/blocks?before='+found[-1]['hash']))
            assert found == candidates[::-1]
            assert not web(api,'/api/v1/blocks?before='+display(10000))
            print('PASS 102 snapshot-only workers, exact totals through twice target-one and 219 block records across pages')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary',default='build/public-pool')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pp-past-') as tmp:
        test(args.binary,Path(tmp))
