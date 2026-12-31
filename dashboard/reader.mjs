// Optional regional dashboard backend. This process has no access to the
// mining database, Bitcoin Core or Stratum. Point Pages at its HTTPS front end.
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';
import {roster, endpoints, fetchSite} from './origins.mjs';
import {siteId,hash,ranges,requireData,ingest,aligned,overview,checkTip,checkScores,checkBlocks,
  checkChart,leaderboard,blockPage,chart} from './regions.mjs';
import {minerView} from './workers.mjs';

const seconds = () => Math.floor(Date.now()/1000);
function fail(status) { throw Object.assign(new Error('Dashboard request failed'),{status}); }

function parse(path) {
  if (path.length > 512 || !/^\/api\/v1\/[a-zA-Z0-9/?&=_-]+$/.test(path)) fail(400);
  const [route,query,extra] = path.slice(8).split('?');
  if (extra !== undefined || query === '') fail(400);
  const miner = /^miners\/([a-zA-Z0-9]{14,90})(?:\/(workers|history|hashrate))?$/.exec(route);
  const kind = miner ? miner[2] || 'live' : route;
  const allowed = new Set();
  if (miner) allowed.add('region');
  else if (!['pool','network','hashrate','blocks','high-scores'].includes(kind)) fail(404);
  if (kind === 'history' || kind === 'hashrate') allowed.add('range');
  if (['live','history','workers'].includes(kind)) allowed.add('offset');
  if (kind === 'blocks') allowed.add('before');
  const args = Object.create(null);
  if (query) for (const pair of query.split('&')) {
    const [key,value,tail] = pair.split('=');
    if (!allowed.delete(key) || !value || tail !== undefined) fail(400);
    args[key] = value;
  }
  if ((args.region && !siteId.test(args.region)) || (args.range && !ranges.has(args.range)) ||
      (args.before && !hash.test(args.before)) ||
      (args.offset && !/^(?:[0-9]{1,6}|1000000)$/.test(args.offset))) fail(400);
  return {kind, address:miner?.[1], region:args.region, before:args.before,
    range:args.range || '24h', offset:Number(args.offset || 0)};
}

const refresh = {'1h':25, '24h':25, '7d':60, '30d':120, '1y':300};
export class Dashboard {
  constructor(sources, settings, fetch = fetchSite, clock = seconds) {
    this.sites = sources.map(s => ({...s,samples:new Map(),charts:new Map(),pending:new Set(),epoch:0}));
    this.settings = settings;
    this.fetch = fetch;
    this.clock = clock;
    this.cache = new Map();
    this.reads = 0;
    this.allowance = 64;
    this.lastRefill = clock();
  }

  // Each site and job can progress independently. Keep only the last good
  // results for slow history routes. Live samples age out regardless of retries.
  async once(site, key, task) {
    if (site.pending.has(key)) return;
    site.pending.add(key);
    try { await task(); }
    catch { /* Freshness is based exclusively on successful responses. */ }
    finally { site.pending.delete(key); }
  }

  expire(site) {
    ++site.epoch;
    for (const key of this.cache.keys()) if (key.startsWith(site.site_id+'/')) this.cache.delete(key);
  }

  async sample() {
    for (const [key,entry] of this.cache) if (entry.until <= this.clock()) this.cache.delete(key);
    await Promise.all(this.sites.map(s => this.once(s,'live',async () => {
      const result = await this.fetch(s,'federation');
      // A temporary timeout may retain the last good history. A different
      // identity, network or fee must immediately stop contributing.
      if (result?.scope !== 'local-solo' || result.schema_version !== 1 || result.site_id !== s.site_id ||
          result.network !== s.network || result.fee_bps !== 0) {
        this.expire(s);
        s.excluded = true;
        s.tip = s.scores = s.blocks = null;
        s.samples.clear();
        s.charts.clear();
        return;
      }
      const boot = s.latest?.boot_id;
      if (!ingest(s,result,this.clock())) return;
      if (boot !== result.boot_id) {
        this.expire(s);
        s.tip = null;
      }
      s.excluded = false;
    })));
  }

  async history() {
    const now = this.clock();
    const jobs = [];
    for (const s of this.sites) {
      if (s.excluded || !s.latest || now-s.latest.sample_end >= 15) continue;
      const epoch = s.epoch;
      const read = async path => {
        // Ignore requests still in flight when a site restarts or is removed.
        requireData(epoch === s.epoch && this.clock()-s.latest.sample_end < 15);
        const response = await this.fetch(s,path);
        requireData(epoch === s.epoch);
        return response;
      };
      jobs.push(this.once(s,'tip',async () => {
        s.tip = checkTip(await read('network'));
      }));
      if (s.token && (!s.scores || now-s.scores.at >= 15)) {
        jobs.push(this.once(s,'scores',async () => {
          const rows = checkScores(s,await read('federation/scores'));
          s.scores = {rows,at:now};
        }));
      }
      if (!s.blocks || now-s.blocks.at >= 15 || s.blocks.tip !== s.latest.prevhash) {
        jobs.push(this.once(s,'blocks',async () => {
          const tip = s.latest.prevhash;
          const rows = [];
          const seen = new Set();
          let page;
          do {
            const suffix = rows.length ? '?before='+rows.at(-1).hash : '';
            page = checkBlocks(await read('blocks'+suffix));
            for (const b of page) {
              requireData(!seen.has(b.hash) && rows.length < 5000);
              seen.add(b.hash);
              rows.push(b);
            }
          } while (page.length === 100);
          s.blocks = {rows,at:now,tip};
        }));
      }
      for (const [range,[span]] of ranges) {
        const old = s.charts.get(range);
        // Native charts can be cached briefly across a UTC boundary. Retry
        // on the next tick until the upstream has opened the new bucket.
        if (old && now-old.at < refresh[range] &&
            old.data.start+old.data.duration-span === Math.floor(now/span)*span) continue;
        jobs.push(this.once(s,range,async () => {
          const data = checkChart(await read('hashrate?range='+range),range,this.clock());
          s.charts.set(range,{data,at:now});
        }));
      }
    }
    await Promise.all(jobs);
  }

  // Cache only short-lived per-address reads in memory. Coalesce simultaneous
  // reads and bound outbound concurrency independently of the overview poll.
  async details(input) {
    const sites = input.region === 'all' ? this.sites :
      input.region ? this.sites.filter(s => s.site_id === input.region) : this.sites.slice(0,1);
    if (!sites.length) fail(400);
    const now = this.clock();
    const deadline = Date.now()+5000;
    let budget = 24;
    const read = (site,path) => {
      const at = this.clock();
      if (site.excluded || !site.latest || at-site.latest.sample_end >= 15 || !site.latest.stats_ok) fail(503);
      const key = site.site_id+'/'+path;
      const cached = this.cache.get(key);
      if (cached && cached.until > at) return cached.value;
      if (at > this.lastRefill) {
        this.allowance = Math.min(64,this.allowance+32*(at-this.lastRefill));
        this.lastRefill = at;
      }
      if (--budget < 0 || this.reads >= 32 || !this.allowance || Date.now() > deadline) fail(503);
      --this.allowance;
      ++this.reads;
      const historical = path.includes('/history?') || path.includes('/hashrate?');
      let until = now+5;
      if (historical) {
        const span = ranges.get(input.range)[0];
        until = Math.min(now+25,(Math.floor(now/span)+1)*span);
      }
      const epoch = site.epoch;
      const value = Promise.resolve().then(() => this.fetch(site,path)).then(data => {
        requireData(epoch === site.epoch);
        return data;
      }).finally(() => { --this.reads; });
      this.cache.delete(key);
      this.cache.set(key,{until,value});
      while (this.cache.size > 128) this.cache.delete(this.cache.keys().next().value);
      return value;
    };
    return minerView(read,sites,input.address,input.kind,input.range,input.offset,now);
  }

  async query(path) {
    const input = parse(path);
    const now = this.clock();
    const {sites} = this;
    if (input.address) return this.details(input);
    if (input.kind === 'pool' || input.kind === 'network')
      return overview(sites,now,this.settings)[input.kind];
    if (input.kind === 'high-scores') {
      if (!sites.some(s => s.scores)) fail(503);
      return leaderboard(sites);
    }
    if (input.kind === 'blocks') {
      if (!sites.some(s => s.blocks)) fail(503);
      return blockPage(sites,input.before);
    }
    if (!sites.some(s => s.charts.has(input.range))) fail(503);
    return chart(sites.map(s => {
      const cached = s.charts.get(input.range);
      const stale = !cached || now-cached.at > refresh[input.range]+15;
      return {site_id:s.site_id,label:s.label,series:cached?.data,stale};
    }),input.range,now);
  }
}

export function server(dashboard) {
  const listener = createServer({maxHeaderSize:8192,requestTimeout:8000,headersTimeout:5000},
    async (req,res) => {
      res.setHeader('Content-Type','application/json; charset=utf-8');
      res.setHeader('Cache-Control','no-store');
      res.setHeader('X-Content-Type-Options','nosniff');
      res.setHeader('Referrer-Policy','no-referrer');
      try {
        if (req.method !== 'GET') fail(405);
        if (req.headers['transfer-encoding'] || Number(req.headers['content-length'] || 0) !== 0) fail(400);
        if (req.url === '/health/ready') {
          const pool = await dashboard.query('/api/v1/pool');
          if (!pool.coverage.reporting) fail(503);
          return res.end('{"ready":true}');
        }
        const value = await dashboard.query(req.url);
        const [, reporting] = aligned(dashboard.sites,dashboard.clock());
        res.setHeader('X-Regional-Reports',String(reporting.size));
        res.end(JSON.stringify(value));
      } catch (error) {
        res.statusCode = [400,404,405].includes(error?.status) ? error.status : 503;
        res.end('{}');
      }
    });
  listener.maxConnections = 256;
  listener.maxRequestsPerSocket = 100;
  listener.setTimeout(10000);
  return listener;
}

async function start() {
  const env = process.env;
  const sources = roster(await readFile(process.argv[2],'utf8'),env);
  const dashboard = new Dashboard(sources,endpoints(env));
  const listen = Number(env.REGION_PORT || 18085);
  const bind = env.REGION_BIND || '127.0.0.1';
  requireData(bind === '127.0.0.1' || bind === '0.0.0.0');
  requireData(Number.isInteger(listen) && listen > 0 && listen < 65536);
  const poll = async () => {
    await dashboard.sample();
    await dashboard.history();
  };
  const timer = setInterval(poll,5000);
  void poll();
  const http = server(dashboard);
  http.listen(listen,bind,() => console.log('Serving '+sources.length+' approved solo sites on '+bind+':'+listen));
  const close = () => { clearInterval(timer); http.close(); };
  process.once('SIGINT',close);
  process.once('SIGTERM',close);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  start().catch(() => { console.error('Check the approved sites, endpoint settings and reader configuration.'); process.exitCode=1; });
}
