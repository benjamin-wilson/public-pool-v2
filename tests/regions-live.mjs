// Invoked by federation.py with two temporary HTTP listeners and no external calls.
import assert from 'node:assert/strict';
import {once} from 'node:events';
import {Dashboard,server} from '../dashboard/reader.mjs';

const {ports,tokens,address,blocks} = JSON.parse(process.env.REGION_TEST_INPUT);
const sources = ports.map((port,i) => ({port,token:tokens[i],network:'regtest',site_id:i?'de-01':'us-01',label:i?'EU':'US'}));
const count = new Map();
let missing = '';
async function local(site,path) {
  if (site.site_id === missing) throw new Error('offline');
  const key = site.site_id+'/'+path;
  count.set(key,(count.get(key)||0)+1);
  const headers = path === 'federation/scores' ? {Authorization:'Bearer '+site.token} : {};
  const response = await fetch('http://127.0.0.1:'+site.port+'/api/v1/'+path,{headers,redirect:'error'});
  assert.equal(response.status,200,path);
  return response.json();
}
const reader = new Dashboard(sources,{stratum_endpoint:'solo.example.org:3333',stratum_port:3333},local);
const api = server(reader);
api.listen(0,'127.0.0.1');
await once(api,'listening');
async function get(path,status=200) {
  const res = await fetch('http://127.0.0.1:'+api.address().port+'/api/v1/'+path);
  assert.equal(res.status,status,path);
  return res.json();
}
try {
  await reader.sample();
  await reader.history();
  const pool = await get('pool');
  assert.equal(pool.coverage.reporting,2);
  assert.equal(pool.active_workers,2);
  assert.equal(pool.connected,2);
  assert.equal(pool.accepted,3);
  assert.equal(pool.hashrate_60s,3*4294.967296/60);
  assert.equal(pool.hashrate,3*4294.967296/pool.hashrate_window_seconds);
  assert.equal((await get('network')).prevhash,blocks.at(-1));
  assert.deepEqual(new Set((await get('blocks')).map(b => b.hash)),new Set(blocks));
  const scores = await get('high-scores');
  assert.equal(scores.length,1);
  assert.equal(scores[0].best,pool.best);
  assert.ok(!('identity' in scores[0]) && !('digest' in scores[0]));
  await get('federation/scores',404);
  await get('federation',404);
  const miner = 'miners/'+address;
  const single = await get(miner);
  assert.equal(single.connected,1);
  assert.equal(count.get('de-01/'+miner),undefined);
  const combined = await get(miner+'?region=all');
  assert.equal(combined.connected,2);
  assert.equal(combined.best,pool.best);
  assert.deepEqual(combined.workers.map(w => w.region),['US','EU']);
  assert.equal((await get(miner+'/workers?offset=1&region=all')).length,1);
  const history = await get(miner+'/history?range=1h&region=all');
  assert.equal(history.workers.length,1);
  assert.equal(history.workers[0].credited_micro,'3');
  assert.deepEqual(history.workers[0].regions,['US','EU']);
  for (const range of ['1h','24h','7d','30d','1y']) {
    for (const prefix of ['',miner+'/']) {
      const chart = await get(prefix+'hashrate?range='+range+(prefix?'&region=all':''));
      assert.equal(chart.regions.length,2);
      const shares = series => series.points.reduce((n,p) => n+p[2],0);
      assert.deepEqual(chart.regions.map(shares),[1,2]);
      assert.equal(shares(chart),3);
      assert.equal(chart.best,pool.best);
    }
  }
  assert.equal(count.get('us-01/'+miner),1);
  assert.ok(tokens.every(token => !JSON.stringify(pool).includes(token)));
  console.log('PASS combined HTTP overview, exact rates, 5 pool and miner graph ranges, blocks, scores and worker pages');
  console.log('PASS single-region lookup privacy, scoped multi-region lookup, request coalescing and score redaction');
} finally {
  api.closeAllConnections();
  api.close();
}
