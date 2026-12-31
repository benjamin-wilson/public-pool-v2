// Presentation only. Each upstream is a solo origin and each region appears
// exactly once. No remote configuration or mining control is accepted.
export const ranges = new Map([
  ['1h', [60, 3600]], ['24h', [600, 86400]], ['7d', [3600, 604800]],
  ['30d', [3600, 2592000]], ['1y', [86400, 31536000]],
]);
export const hash = /^[a-f0-9]{64}$/;
const validHash = h => typeof h === 'string' && hash.test(h);
const validAddress = a => typeof a === 'string' && /^[a-zA-Z0-9]{14,90}$/.test(a);
export const siteId = /^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/;
export const uint = n => Number.isSafeInteger(n) && n >= 0;
export const amount = n => Number.isFinite(n) && n >= 0 && n <= 1e90;
export const digits = n => typeof n === 'string' && /^(0|[1-9][0-9]{0,95})$/.test(n);
export const printable = (v, n) => typeof v === 'string' && Buffer.byteLength(v) <= n &&
  !/[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029\uFFFD]/u.test(v);
export function countValue(n) {
  return n <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(n) : n.toString();
}
export function requireData(condition) {
  if (!condition) throw new Error('Invalid regional data');
}

function checkIdentity(site, data) {
  requireData(data?.scope === 'local-solo' && data.schema_version === 1 &&
    data.site_id === site.site_id && data.network === site.network);
}

// Treat each complete response as a replacement. The same timestamp must
// never add work, and an old process cannot overwrite a newer one.
export function ingest(site, data, now) {
  checkIdentity(site, data);
  const t = data.sample_end;
  requireData(data.fee_bps === 0 && typeof data.boot_id === 'string' &&
    /^[a-f0-9]{16}$/.test(data.boot_id) &&
    uint(t) && t % 5 === 0 && uint(data.started_at) && data.started_at < t &&
    uint(data.observed_at) && data.observed_at > t && data.observed_at <= t+5 &&
    data.observed_at <= now+2 && t <= now && now-t < 15 &&
    typeof data.online === 'boolean' && typeof data.stats_ok === 'boolean' &&
    typeof data.local_ok === 'boolean' && typeof data.storage_ok === 'boolean' &&
    (!data.storage_ok || data.local_ok) &&
    uint(data.job_height) && data.job_height <= 0x7fffffff &&
    (validHash(data.prevhash) || (!data.online && data.prevhash === '')) &&
    uint(data.connected) && data.connected <= 1000000 &&
    uint(data.active_workers) && data.active_workers <= data.connected &&
    data.active_worker_window_seconds === 300 && amount(data.best));
  const totals = data.run_totals;
  requireData(digits(totals?.accepted) && BigInt(totals.accepted) <= 0xffffffffffffffffn);
  requireData(Array.isArray(data.windows) && data.windows.length === 2);
  for (const [index, seconds] of [60,300+t%60].entries()) {
    const w = data.windows[index];
    requireData(w.seconds === seconds && digits(w.credited_micro) && uint(w.accepted) &&
      BigInt(w.accepted) <= BigInt(totals.accepted) && typeof w.complete === 'boolean' &&
      (!w.complete || (data.stats_ok && data.started_at < t-seconds)));
  }
  requireData(data.windows[0].accepted <= data.windows[1].accepted &&
    BigInt(data.windows[0].credited_micro) <= BigInt(data.windows[1].credited_micro));
  const prior = site.latest;
  if (prior && t <= prior.sample_end) return false;
  if (prior && data.boot_id !== prior.boot_id) {
    requireData(data.started_at >= prior.sample_end);
    site.samples.clear();
  } else if (prior) {
    requireData(data.started_at === prior.started_at &&
      BigInt(totals.accepted) >= BigInt(prior.run_totals.accepted));
  }
  site.latest = data;
  site.samples.set(t,data);
  for (const end of site.samples.keys()) if (now-end >= 15) site.samples.delete(end);
  return true;
}

// Maximize coverage before choosing the newest aligned cutoff. Separate
// origins rarely complete both HTTP requests at precisely the same moment.
export function aligned(sites, now) {
  const groups = new Map();
  for (const site of sites) {
    if (site.excluded || !site.latest?.stats_ok) continue;
    for (const [end, sample] of site.samples) {
      if (now < end || now-end >= 15 || !sample.stats_ok) continue;
      if (!groups.has(end)) groups.set(end, new Map());
      groups.get(end).set(site.site_id, sample);
    }
  }
  const best = [...groups.entries()].sort(([a,x],[b,y]) => y.size-x.size || b-a)[0];
  return best || [null,new Map()];
}

function workRate(samples, index) {
  if (!samples.length) return null;
  const work = samples.reduce((n, s) => n + BigInt(s.windows[index].credited_micro), 0n);
  return Number(work) * 4294.967296 / samples[0].windows[index].seconds;
}

export function overview(sites, now, endpoints) {
  const [end, group] = aligned(sites, now);
  const live = [...group.values()];
  const count = key => live.reduce((n, s) => n + s[key], 0);
  const accepted = live.reduce((n, s) => n + BigInt(s.run_totals.accepted), 0n);
  const regions = sites.map(site => {
    const s = group.get(site.site_id);
    return { site_id: site.site_id, label: site.label, reporting: !!s, last_seen: site.latest?.observed_at ?? null,
      online: !!s?.online, storage_ok: s?.storage_ok ?? null, connected: s?.connected ?? null, active_workers: s?.active_workers ?? null,
      hashrate: s ? workRate([s],1) : null, hashrate_60s: s ? workRate([s],0) : null,
      warming: !!s && !s.windows[1].complete };
  });
  const reference = sites.find(s => group.get(s.site_id)?.online && s.tip &&
    s.tip.prevhash === group.get(s.site_id).prevhash && s.tip.height === group.get(s.site_id).job_height);
  const tips = new Set(live.filter(s => s.online).map(s => s.prevhash));
  const coverage = {
    reporting: live.length, total: sites.length, sample_end: end,
    warming: regions.some(r => r.warming), tip_disagreement: tips.size > 1,
    scores_current: sites.every(s => s.scores && now-s.scores.at < 60),
    blocks_current: sites.every(s => s.blocks && now-s.blocks.at < 60),
  };
  const history = sites.filter(s => !s.excluded && s.latest);
  const pool = {
    ...endpoints, profile: 'regional', version: 'V2', network: sites[0].network,
    coverage, regions, online: live.some(s => s.online), fee_bps: 0,
    local_ok: !!live.length && live.every(s => s.local_ok),
    storage_ok: !!live.length && live.every(s => s.storage_ok),
    active_worker_window_seconds: 300, active_workers: live.length ? count('active_workers') : null,
    connected: live.length ? count('connected') : null, hashrate: workRate(live,1),
    hashrate_60s: workRate(live,0), hashrate_window_seconds: live[0]?.windows[1].seconds ?? null,
    accepted: live.length ? countValue(accepted) : null,
    best: history.length ? Math.max(...history.map(s => Math.max(s.latest.best, s.scores?.rows[0]?.best || 0,
      ...Array.from(s.charts.values(), c => c.data.best)))) : null,
  };
  return {pool,network:reference?.tip ?? null};
}

export function checkTip(n) {
  if (n === null) return null;
  const {height, prevhash, difficulty, reward, transactions} = n;
  requireData(uint(height) && height <= 0x7fffffff && validHash(prevhash) && amount(difficulty) &&
    uint(reward) && reward <= 2100000000000000 && uint(transactions));
  const result = {height,prevhash,difficulty,reward,transactions};
  if (n.bits != null || n.target != null) {
    requireData(typeof n.bits === 'string' && /^[a-f0-9]{8}$/.test(n.bits) && validHash(n.target));
    result.bits = n.bits;
    result.target = n.target;
  }
  if (n.difficulty_micro) {
    requireData(digits(n.difficulty_micro) || n.difficulty_micro === 'infinite');
    result.difficulty_micro = n.difficulty_micro;
  }
  return result;
}

export function checkScores(site, result) {
  checkIdentity(site,result);
  requireData(Array.isArray(result.rows) && result.rows.length <= 10);
  return result.rows.map(({identity, digest, difficulty_micro, best, device, at}) => {
    requireData(validHash(identity) && (digest === '' || validHash(digest)) &&
      (digits(difficulty_micro) || difficulty_micro === 'infinite' || difficulty_micro === '') &&
      amount(best) && typeof device === 'string' && /^[a-zA-Z0-9_.+-]{0,24}$/.test(device) && uint(at) && at <= 8640000000000);
    return {identity,digest,difficulty_micro,best,device,at};
  });
}

export function leaderboard(sites) {
  const list = [];
  for (const s of sites) {
    for (const entry of s.scores?.rows || []) list.push({...entry, region:s.label});
  }
  // Exact display-order digests break ties even above Number precision.
  list.sort((a,b) => a.digest && b.digest
    ? (a.digest < b.digest ? -1 : a.digest > b.digest ? 1 : a.at-b.at)
    : b.best-a.best || Number(!!b.digest)-Number(!!a.digest) || a.at-b.at);
  const seen = new Set();
  const rows = [];
  for (const row of list) {
    if (seen.has(row.identity)) continue;
    seen.add(row.identity);
    const {difficulty_micro,best,device,at,region} = row;
    rows.push({rank:rows.length+1, difficulty_micro,best,device,at,region});
    if (rows.length === 10) break;
  }
  return rows;
}

export function checkBlocks(rows) {
  requireData(Array.isArray(rows) && rows.length <= 100);
  return rows.map(({hash:id,height,at,worker,address:login,reward,status}) => {
    requireData(validHash(id) && uint(height) && height <= 0x7fffffff && uint(at) && at <= 8640000000000 &&
      printable(worker,64) && validAddress(login) && uint(reward) && reward <= 2100000000000000 &&
      typeof status === 'string' && /^[a-z0-9_.-]{1,96}$/i.test(status));
    return {hash:id,height,at,worker,address:login,reward,status};
  });
}

export function blockPage(sites, before) {
  const distinct = new Map();
  for (const site of sites) {
    for (const row of site.blocks?.rows || []) {
      const old = distinct.get(row.hash);
      if (!old || site.blocks.at > old.updated)
        distinct.set(row.hash,{...row, region:site.label, updated:site.blocks.at});
    }
  }
  const rows = [...distinct.values()].sort((a,b) => b.at-a.at || a.hash.localeCompare(b.hash));
  const start = before ? rows.findIndex(b => b.hash === before)+1 : 0;
  if (before && !start) return [];
  return rows.slice(start,start+100).map(({updated,...row}) => row);
}

export function checkChart(data, range, now) {
  const [span,duration] = ranges.get(range);
  const {start,points,best} = data;
  requireData(data.span === span && data.duration === duration && uint(start) && start%span === 0 &&
    Math.abs(start+duration-span-now) <= 2*span && Array.isArray(points) &&
    points.length <= duration/span && amount(best));
  let last = -1;
  for (const p of points) {
    requireData(Array.isArray(p) && p.length === 3 && uint(p[0]) && p[0]%span === 0 &&
      p[0] > last && p[0] >= start && p[0] < start+duration && amount(p[1]) && uint(p[2]));
    last = p[0];
  }
  return {span,duration,start,points,best};
}

export function chart(sources, range, now) {
  const [span,duration] = ranges.get(range);
  const start = (Math.floor(now/span)+1)*span-duration;
  const totals = new Map();
  let best = 0;
  const regions = sources.map(({site_id,label,series,stale}) => {
    const points = [];
    for (const [at,rate,shares] of series?.points || []) {
      if (at < start || at >= start+duration) continue;
      // A response cached across a boundary contains a partially filled
      // last bucket. Wait for a closed copy to avoid a spurious rate drop.
      if (at === series.start+duration-span && (stale || at < start+duration-span)) continue;
      const p = totals.get(at) || [at,0,0];
      p[1] += rate;
      p[2] += shares;
      requireData(uint(p[2]));
      totals.set(at,p);
      points.push([at,rate,shares]);
    }
    best = Math.max(best,series?.best || 0);
    return {site_id,label,points,available:!!series && !stale};
  });
  const coverage = {reporting:regions.filter(s => s.available).length,total:regions.length};
  return {span,duration,start,best,regions,coverage,points:[...totals.values()].sort((a,b) => a[0]-b[0])};
}
