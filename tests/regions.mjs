// No external services. The real reader, HTTP routing and merge functions
// consume deterministic local responses with independent clocks and boots.
import assert from 'node:assert/strict';
import {once} from 'node:events';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {endpoints,fetchSite,publicAddress,roster} from '../dashboard/origins.mjs';
import {server} from '../dashboard/reader.mjs';
import {aligned,blockPage,chart,checkBlocks,checkChart,checkScores,checkTip,ingest,leaderboard,overview,ranges} from '../dashboard/regions.mjs';
import {fixture,login,sample,sites} from './region-fixture.mjs';

const t0 = 1800000000;
const api = '/api/v1/';
const miner = api+'miners/'+login;
const key = n => n.toString(16).padStart(64,'0');
const freshSites = () => sites.map(s => ({...s,samples:new Map(),charts:new Map()}));
const first = () => freshSites()[0];
const env = {REGION_STRATUM_ENDPOINT:'solo.example.org:3333'};
const header = 'site_id,region,network,stratum_ip,stats_origin,include_stats';
const row = 'us-01,US,mainnet,192.0.2.1,https://us.example.org,1';
const second = 'de-01,EU,mainnet,,https://eu.example.org,1';
const populated = async () => {
  const state = fixture();
  state.now = t0+2;
  await state.refresh();
  return state;
};

test('only approved, unique zero-fee mainnet origins and operator-selected endpoints', async () => {
  const example = await readFile(new URL('../dashboard/regions.example.csv',import.meta.url),'utf8');
  assert.equal(roster(example,{}).length,1);
  const text = [header,row,second].join('\r\n');
  const configured = roster(text,{REGION_SCORE_TOKEN_DE_01:'e'.repeat(64)});
  assert.deepEqual(configured.map(s=>s.site_id),['us-01','de-01']);
  assert.equal(configured[0].token,'');
  assert.equal(configured[1].token,'e'.repeat(64));
  assert.equal(configured[0].origin,'https://us.example.org');
  assert.equal(configured[0].ip,undefined);
  for (const bad of ['http://us.example.org','https://user@us.example.org','https://us.example.org/path',
    'https://us.example.org/','https://us.example.org:443','https://us.example.org?x=1',
    'https://10.0.0.1','https://[::1]','https://node.local','https://web.public-pool.io']) {
    assert.throws(()=>roster(text.replace('https://us.example.org',bad),{}));
    assert.throws(()=>fetchSite({origin:bad},'federation'));
  }
  for (const [old,value] of [['de-01','us-01'],['EU','us'],['eu.example','us.example'],['us-01','all'],
    ['us-01','-us'],['US','<img>'],['mainnet','regtest'],['192.0.2.1','not-an-ip']])
    assert.throws(()=>roster(text.replace(old,value),{}));
  assert.throws(()=>roster(text,{REGION_SCORE_TOKEN_US_01:'a'.repeat(64),REGION_SCORE_TOKEN_DE_01:'a'.repeat(64)}));
  assert.throws(()=>roster(text,{REGION_SCORE_TOKEN_US_01:'wrong'}));
  assert.throws(()=>roster(header+'\nde-01,EU,mainnet,,,0',{}));
  assert.throws(()=>roster(header+'\n'+Array.from({length:9},(_,i)=>
    's'+i+',S'+i+',mainnet,,https://s'+i+'.example.org,1').join('\n'),{}));
  assert.equal(endpoints(env).stratum_port,3333);
  for (const bad of [{REGION_STRATUM_ENDPOINT:''},{REGION_TLS_ENDPOINT:'https://tls.example.org'},
    {REGION_BACKUP_ENDPOINT:env.REGION_STRATUM_ENDPOINT},{REGION_BACKUP_ENDPOINT:'127.0.0.1:3333'},
    {REGION_SV2_ENDPOINT:'sv2.example.org:23330'},{REGION_TLS_ENDPOINT:'tls.example.org:65536'}])
    assert.throws(()=>endpoints({...env,...bad}));
  const urls = endpoints({...env,REGION_SV2_ENDPOINT:'sv2.example.org:23330',REGION_SV2_AUTHORITY:'x'.repeat(44),
    REGION_BACKUP_ENDPOINT:'backup.example.org:3333'});
  assert.equal(urls.sv2_port,23330);
  assert.equal(urls.backup_endpoint,'backup.example.org:3333');
});

test('a colocated source needs a matching operator grant and keeps credentials on the score path', async t => {
  const local = row.replace('https://us.example.org','local');
  const table = [header,local,second].join('\n');
  const auth = 'a'.repeat(64);
  const calls = [];
  const native = createServer((req,res) => {
    calls.push([req.url,req.headers.authorization]);
    if (req.url.endsWith('/blocks')) {
      res.writeHead(302,{Location:'/api/v1/network'});
      return res.end();
    }
    res.setHeader('Content-Type','application/json');
    res.end('{"ok":true}');
  });
  native.listen(0,'127.0.0.1');
  await once(native,'listening');
  t.after(() => native.close());
  const config = {REGION_LOOPBACK:'us-01:'+native.address().port,REGION_SCORE_TOKEN_US_01:auth};
  for (const bad of ['','de-01:18086','us-01:0','us-01:80','us-01:65536','us-01:18086:2',
    'us-01:018086','us-01:127.0.0.1:18086','us-01:18086/path'])
    assert.throws(()=>roster(table,{REGION_LOOPBACK:bad}));
  for (const origin of ['http://127.0.0.1:18086','https://us.example.org','http://localhost','local:18086'])
    assert.throws(()=>roster(table.replace('local',origin),config));
  assert.throws(()=>fetchSite({origin:'local',port:native.address().port},'network'));
  const [s,remote] = roster(table,config);
  assert.equal(remote.origin,'https://eu.example.org');
  assert.throws(()=>fetchSite(s,'diagnostics'));
  assert.deepEqual(await fetchSite({...s},'federation'),{ok:true});
  assert.deepEqual(await fetchSite(s,'federation/scores'),{ok:true});
  await assert.rejects(fetchSite(s,'blocks'));
  assert.deepEqual(calls,[[api+'federation',undefined],[api+'federation/scores','Bearer '+auth],[api+'blocks',undefined]]);
});

test('outbound TLS stays on approved paths and public IPv4 space', () => {
  for (const address of ['0.0.0.0','10.1.1.3','100.64.0.1','127.0.0.1','169.254.1.1','172.31.255.255',
    '192.0.2.11','192.168.2.1','198.19.1.1','198.51.100.12','203.0.113.3','224.0.0.1','255.255.255.255',
    '::ffff:127.0.0.1','localhost','::1']) assert.equal(publicAddress(address),false,address);
  assert.equal(publicAddress('1.1.1.1'),true);
  const [s] = roster(header+'\n'+row,{});
  for (const path of ['diagnostics','../metrics','federation/scores','federation?site=us','hashrate?range=4h',
    'miners/'+login+'/history?range=1h&offset=0&debug=1','//external.example.org/'])
    assert.throws(()=>fetchSite(s,path));
});

test('snapshots replace, align and expire without adding repeat work', () => {
  const sources = freshSites();
  const [a,b] = sources;
  for (const site of sources) {
    assert.equal(ingest(site,sample(site,t0),t0+1),true);
    assert.equal(ingest(site,sample(site,t0),t0+3),false);
    assert.equal(site.samples.size,1);
  }
  ingest(a,sample(a,t0+5),t0+6);
  assert.equal(aligned(sources,t0+6)[0],t0);
  assert.equal(ingest(a,sample(a,t0),t0+7),false);
  const combined = overview(sources,t0+8,{});
  assert.equal(combined.pool.coverage.reporting,2);
  assert.equal(combined.pool.active_workers,24231);
  assert.equal(combined.pool.connected,62786);
  assert.equal(combined.pool.best,38570000000000);
  assert.ok(Math.abs(combined.pool.hashrate/1e15-50)<1e-9);
  assert.equal(combined.pool.accepted,2650992);
  assert.ok(!('rejected' in combined.pool) && !('stale' in combined.pool));
  assert.equal(overview(sources,t0+15,{}).pool.coverage.reporting,1);
  assert.equal(overview(sources,t0+20,{}).pool.hashrate,null);
  assert.equal(overview(sources,t0+20,{}).pool.active_workers,null);
  const next = sample(b,t0+10,t0+7);
  next.run_totals.accepted='0';
  next.windows.forEach(w=>{w.accepted=0;w.credited_micro='0';});
  ingest(b,next,t0+11);
  assert.equal(b.samples.size,1);
  assert.equal(overview(sources,t0+11,{}).pool.coverage.warming,true);
  assert.throws(()=>ingest(b,sample(b,t0+15),t0+16));
  assert.throws(()=>ingest(a,{...sample(a,t0+10),run_totals:next.run_totals},t0+11));
});

test('wrong scope, fees, future times, bad shapes and backwards counters are rejected', () => {
  const update = sample(first(),t0);
  for (const difference of [{fee_bps:1},{scope:'combined'},{network:'testnet4'},{site_id:'xx'},
    {schema_version:2},{local_ok:false},{connected:-1},{active_workers:9999999},{active_worker_window_seconds:60},
    {sample_end:t0+1},{observed_at:t0+5},{prevhash:[key(1)]},{boot_id:['a'.repeat(16)]},{best:Infinity},
    {windows:[update.windows[0],update.windows[0]]},{run_totals:{accepted:'18446744073709551616'}}])
    assert.throws(()=>ingest(first(),{...update,...difference},t0+1));
  assert.throws(()=>ingest(first(),update,t0+15));
  const previous = first();
  const value = sample(previous,t0+5);
  value.run_totals.accepted='1000000';
  ingest(previous,update,t0+1);
  assert.throws(()=>ingest(previous,value,t0+6));
  value.run_totals.accepted=update.run_totals.accepted;
  value.stats_ok=false;
  value.windows.forEach(w=>w.complete=false);
  ingest(previous,value,t0+6);
  assert.equal(overview([previous],t0+6,{}).pool.coverage.reporting,0);
});

test('large amounts sum as integers, with one rounding step for a display rate', () => {
  const sources = freshSites();
  const amount = 50000000000000000000000000n;
  for (const s of sources) {
    const data=sample(s,t0);
    data.run_totals.accepted='18446744073709551615';
    data.windows.forEach(w=>w.credited_micro=amount.toString());
    ingest(s,data,t0+1);
  }
  const {pool} = overview(sources,t0+1,{});
  assert.equal(pool.accepted,'36893488147419103230');
  assert.equal(pool.hashrate,Number(amount*2n)*4294.967296/300);
});

test('all graph periods preserve gaps, true zeros, staggered boundaries and per-site values', () => {
  for (const [range,[span,duration]] of ranges) {
    const now = Math.floor(t0/span)*span+2;
    const start = now-2+span-duration;
    const raw = {span,duration,start,points:[[start,0,1],[start+span*2,101,12]],best:999};
    const a = checkChart(raw,range,now);
    const b = checkChart({...raw,start:start-span,points:[[start-span,10,1],[start+span*2,50,3]]},range,now);
    const result = chart([{...sites[0],series:a},{...sites[1],series:b}],range,now);
    assert.deepEqual(result.points,[[start,0,1],[start+span*2,151,15]]);
    assert.deepEqual(result.regions[1].points,[[start+span*2,50,3]]);
    assert.deepEqual(result.regions[0].points,a.points);
    assert.equal(result.best,999);
    assert.equal(result.coverage.reporting,2);
    assert.throws(()=>checkChart({...raw,points:[raw.points[0],raw.points[0]]},range,now));
    assert.throws(()=>checkChart({...raw,points:[[start+1,5,1]]},range,now));
    assert.throws(()=>checkChart({...raw,points:[[start,-2,1]]},range,now));
  }
});

test('outage keeps history, drops stale live values and fills gaps on return', async () => {
  const state = await populated(), r=state.reader;
  state.offline.add('de-01');
  state.now += 122;
  await state.refresh();
  const p=await r.query(api+'pool');
  assert.equal(p.coverage.reporting,1);
  assert.equal(p.coverage.scores_current,false);
  assert.equal(p.regions[1].hashrate,null);
  assert.equal(p.best,38570000000000);
  const old=await r.query(api+'hashrate?range=1h');
  assert.equal(old.coverage.reporting,1);
  assert.equal(old.regions[1].points.length,57);
  assert.equal((await r.query(api+'blocks')).length,2);
  assert.equal((await r.query(api+'high-scores')).length,10);
  state.offline.clear();
  state.now+=5;
  await state.refresh();
  const restored = await r.query(api+'hashrate?range=1h');
  assert.equal(restored.coverage.reporting,2);
  assert.equal(restored.regions[1].points.length,60);
  assert.equal((await r.query(api+'pool')).coverage.reporting,2);
});

test('a changed site is excluded immediately, including cached scores and address data', async () => {
  const state=await populated(),r=state.reader;
  const original=r.fetch;
  await r.query(miner+'?region=all');
  state.now+=1;
  const mark=state.calls.length;
  r.fetch=async (site,path) => site.label==='EU' && path==='federation'
    ? {...sample(site,t0),fee_bps:200} : original(site,path);
  await state.refresh();
  assert.equal((await r.query(api+'pool')).coverage.reporting,1);
  assert.equal((await r.query(api+'blocks')).length,1);
  assert.ok((await r.query(api+'high-scores')).every(s=>s.region==='US'));
  assert.equal((await r.query(miner+'?region=all')).coverage.reporting,1);
  assert.ok(state.calls.slice(mark).every(([s])=>s!=='de-01'));
  assert.ok([...r.cache.keys()].every(k=>!k.startsWith('de-01/')));
});

test('score merging uses full digests, one payout identity and no private fields', async () => {
  const state=await populated(),r=state.reader;
  const high=await r.query(api+'high-scores');
  assert.deepEqual(high.map(e=>e.rank),[1,2,3,4,5,6,7,8,9,10]);
  assert.equal(high[0].region,'EU');
  assert.ok(high.every((s,i)=>!i || high[i-1].best>=s.best));
  const row=r.sites[0].scores.rows[0];
  const x={...row,best:5e19,digest:key(1000),at:10};
  const y={...x,digest:key(999),at:20};
  const only=leaderboard([{label:'US',scores:{rows:[x]}},{label:'EU',scores:{rows:[y]}}]);
  assert.equal(only.length,1);
  assert.equal(only[0].region,'EU');
  assert.equal(only[0].at,20);
  assert.equal(leaderboard([{label:'EU',scores:{rows:[{...x,digest:''},y]}}])[0].at,20);
  for (const value of [...high,...only]) {
    assert.deepEqual(Object.keys(value).sort(),['at','best','device','difficulty_micro','rank','region']);
  }
  for (const bad of [{identity:[key(1)]},{device:'<img>'},{digest:'bad'},{at:Infinity},{difficulty_micro:'0.1'}])
    assert.throws(()=>checkScores(sites[0],{...sample(sites[0],t0),rows:[{...row,...bad}]}));
});

test('a block hash is counted once, a competing hash at the same height remains distinct', () => {
  const rows = Array.from({length:104},(_,i)=>({hash:key(i),height:500,worker:'rig',address:login,
    at:1000-i,reward:312500000,status:'accepted'}));
  const sources=[{label:'US',blocks:{at:100,rows:checkBlocks(rows.slice(0,100))}},
    {label:'EU',blocks:{at:105,rows:checkBlocks([{...rows[1],status:'orphaned'},...rows.slice(100)])}}];
  const page=blockPage(sources);
  assert.equal(page.length,100);
  assert.equal(page[1].status,'orphaned');
  assert.equal(page[1].region,'EU');
  assert.deepEqual(blockPage(sources,page.at(-1).hash).map(b=>b.hash),rows.slice(100).map(b=>b.hash));
  assert.deepEqual(blockPage(sources,key(200)),[]);
  for (const bad of [{address:[login]},{worker:'bad\u202e'},{hash:[key(1)]},{status:['accepted']},{at:-1}])
    assert.throws(()=>checkBlocks([{...rows[0],...bad}]));
});

test('network fields come from one matching template, with visible tip disagreement', async () => {
  const state=await populated(),r=state.reader;
  const n=await r.query(api+'network');
  assert.equal(n.transactions,3242);
  assert.equal(n.reward,314278490);
  const tip=checkTip({...n,bits:'180128fe',target:key(100),private:true});
  assert.equal(tip.difficulty_micro,'135073190226893000000');
  assert.ok(!('private' in tip));
  assert.throws(()=>checkTip({...tip,prevhash:[tip.prevhash]}));
  const other=r.sites[1];
  other.latest.prevhash=key(239);
  assert.equal((await r.query(api+'pool')).coverage.tip_disagreement,true);
  r.sites[0].tip=null;
  assert.equal(await r.query(api+'network'),null);
});

test('worker privacy, explicit sharing, cache expiry and single-site outage', async () => {
  const state=await populated(),r=state.reader;
  const one=await r.query(miner);
  assert.deepEqual(one.workers.map(w=>w.region),['US']);
  assert.equal(state.calls.filter(([s,p])=>s==='de-01' && p.startsWith('miners/')).length,0);
  const [both,again]=await Promise.all([r.query(miner+'?region=all'),r.query(miner+'?region=all')]);
  assert.deepEqual(both,again);
  assert.equal(both.connected,2);
  assert.equal(both.hashrate,5e12);
  assert.equal(both.accepted,228);
  assert.equal(new Set(both.workers.map(w=>w.session)).size,2);
  assert.equal(new Set(both.workers.map(w=>w.worker)).size,1);
  assert.doesNotMatch(JSON.stringify(both),/"(?:rejected|stale)"/);
  assert.equal(state.calls.filter(([,p])=>p.startsWith('miners/')).length,2);
  const history=await r.query(miner+'/history?range=7d&region=all');
  assert.equal(history.workers[0].credited_micro,'102400000000000');
  assert.equal(history.workers[0].accepted,512);
  assert.deepEqual(history.workers[0].regions,['US','EU']);
  state.offline.add('de-01');
  state.now+=30;
  await state.refresh();
  assert.equal(r.cache.size,0);
  assert.equal((await r.query(miner+'?region=all')).coverage.reporting,1);
  await assert.rejects(()=>r.query(miner+'?region=de-01'),{status:503});
  await assert.rejects(()=>r.query(miner+'?region=other'),{status:400});
});

test('an address with hundreds of miners can turn the page across a site boundary', async () => {
  const state=await populated(),r=state.reader,original=r.fetch;
  r.fetch=async (site,path) => {
    const base=await original(site,'miners/'+login);
    const start=Number(path.split('offset=')[1] || 0);
    const workers=Array.from({length:Math.min(250,305-start)},(_,i)=>({...base.workers[0],session:String(start+i)}));
    return path.includes('/workers?') ? workers : {...base,connected:305,workers};
  };
  const page = await r.query(miner+'?region=all&offset=250');
  assert.equal(page.connected,610);
  assert.equal(page.workers.length,250);
  assert.equal(page.workers[54].session,'us-01/304');
  assert.equal(page.workers[55].session,'de-01/0');
  const last = await r.query(miner+'/workers?offset=500&region=all');
  assert.equal(last.length,110);
  assert.equal(last[0].session,'de-01/195');
  assert.equal(last.at(-1).session,'de-01/304');
  assert.deepEqual(await r.query(miner+'/workers?offset=610&region=all'),[]);
});

test('paged historical names combine before slicing and credit stays exact above 64 bits', async () => {
  const state=await populated(),r=state.reader,original=r.fetch;
  const wide='50000000000000000000000000';
  r.fetch=async (site,path) => {
    const page=await original(site,path);
    const offset=Number(path.split('offset=')[1]);
    const workers=Array.from({length:Math.min(50,106-offset)},(_,i)=>({...page.workers[0],
      worker:'rig'+String(i+offset).padStart(3,'0'),credited_micro:wide}));
    return {...page,offset,more:offset+50<106,workers};
  };
  const mid=await r.query(miner+'/history?range=30d&region=all&offset=50');
  assert.equal(mid.workers.length,50);
  assert.equal(mid.workers[0].worker,'rig050');
  assert.equal(mid.workers[0].credited_micro,(2n*BigInt(wide)).toString());
  assert.equal(mid.more,true);
  const last=await r.query(miner+'/history?range=30d&region=all&offset=100');
  assert.deepEqual(last.workers.map(w=>w.worker),['rig100','rig101','rig102','rig103','rig104','rig105']);
  assert.equal(last.more,false);
});

test('public reads cannot initiate arbitrary upstream traffic, even for a new address', async () => {
  const state=await populated(),r=state.reader;
  const mark=state.calls.length;
  for (const path of ['/metrics','/api/v1/diagnostics',api+'federation',api+'federation/scores',
    api+'network?site=us-01',api+'pool?region=all',api+'hashrate?range=2d',api+'blocks?before=xyz',
    miner+'?region=US',miner+'?region=all&region=us-01',miner+'?region=all%26extra',
    miner+'/history?offset=1000001',miner+'?origin=https://other.example.org',miner+'/workers?offset=-1',
    miner+'/hashrate?range=7d&offset=0','//example.org/api/v1/pool',api+'../api/v1/network',api+'miners/'+'a'.repeat(600)])
    await assert.rejects(()=>r.query(path),e=>e.status===400 || e.status===404);
  await r.query(api+'hashrate?range=1y');
  await r.query(api+'blocks');
  await r.query(api+'high-scores');
  assert.equal(state.calls.length,mark);
});

test('bound outstanding addresses and release the budget even after an error', async () => {
  const state=await populated(),r=state.reader;
  let release;
  const gate=new Promise(resolve=>release=resolve);
  let total=0;
  r.fetch=async () => { total++;await gate;throw new Error('fixture error'); };
  const pending=Array.from({length:100},(_,i)=>r.query(miner+i));
  const done=Promise.allSettled(pending);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(r.reads,32);
  assert.equal(total,32);
  release();
  assert.ok((await done).every(res=>res.reason?.status===503));
  assert.equal(r.reads,0);
  for (let i=100;i<140;i++) await assert.rejects(()=>r.query(miner+i),{status:503});
  assert.equal(total,64);
  state.now++;
  await assert.rejects(()=>r.query(miner+999),{status:503});
  assert.equal(total,65);
});

test('reader HTTP readiness follows fresh reports and returns no raw scores or counters', async () => {
  const state=await populated(),r=state.reader;
  const http=server(r);
  http.listen(0,'127.0.0.1');
  await once(http,'listening');
  const url='http://127.0.0.1:'+http.address().port;
  try {
    assert.equal((await fetch(url+'/health/ready')).status,200);
    for (const path of [api+'pool',api+'high-scores',miner+'?region=all',miner+'/workers?region=all']) {
      const response=await fetch(url+path);
      assert.equal(response.status,200);
      assert.equal(response.headers.get('cache-control'),'no-store');
      assert.equal(response.headers.get('x-regional-reports'),'2');
      const body=await response.text();
      assert.doesNotMatch(body,/"(?:rejected|stale|identity|digest|token|origin)"/);
      for (const s of sites) assert.ok(!body.includes(s.token));
    }
    assert.equal((await fetch(url+api+'pool',{method:'POST'})).status,405);
    assert.equal((await fetch(url+api+'federation/scores')).status,404);
    state.now+=15;
    assert.equal((await fetch(url+'/health/ready')).status,503);
    const cold=await fetch(url+api+'pool');
    assert.equal(cold.headers.get('x-regional-reports'),'0');
    assert.equal((await cold.json()).hashrate,null);
  } finally {
    http.closeAllConnections();
    http.close();
  }
});

test('a cached open bucket never turns into a low completed point at a UTC boundary', async () => {
  const state=await populated(),r=state.reader;
  const old=r.sites[0].charts.get('1h').data;
  const raw=r.fetch;
  let repeats=0;
  r.fetch=async (site,path) => {
    if (site.label==='US' && path==='hashrate?range=1h' && repeats++===0) {
      return {...old,points:[...old.points.slice(0,-1),[t0,1,1]]};
    }
    return raw(site,path);
  };
  state.now+=60;
  await state.refresh();
  let data=await r.query(api+'hashrate?range=1h');
  assert.equal(data.regions[0].points.at(-1)[0],t0-60);
  state.now+=5;
  await state.refresh();
  data=await r.query(api+'hashrate?range=1h');
  assert.equal(repeats,2);
  assert.equal(data.regions[0].points.at(-2)[0],t0);
  assert.ok(data.regions[0].points.at(-2)[1]>1e15);
});
