import {amount, chart, checkChart, countValue, digits, printable, ranges, requireData, uint} from './regions.mjs';

function worker(row, site) {
  const {worker,session,agent,tls,protocol,connected_at,active,last_credited_share,hashrate,
    accepted,best,difficulty,difficulty_micro,last_share} = row;
  requireData(printable(worker,64) && printable(session,128) && printable(agent,256) &&
    typeof tls === 'boolean' && typeof active === 'boolean' &&
    ['v1','sv2-standard','sv2-extended'].includes(protocol) &&
    uint(accepted) && [connected_at,last_credited_share,last_share].every(t =>
      uint(t) && t <= 8640000000000) &&
    amount(hashrate) && amount(best) && amount(difficulty) && digits(difficulty_micro));
  return {worker,session:site.site_id+'/'+session,region:site.label,agent,tls,protocol,connected_at,active,
    last_credited_share,hashrate,accepted,best,difficulty,difficulty_micro,last_share};
}

function checkLive(data, address, site) {
  const {connected,active_workers,active_worker_window_seconds,hashrate,accepted,best,workers} = data;
  requireData(data.address === address && [connected,active_workers,accepted].every(uint) &&
    connected <= 1000000 && active_workers <= connected &&
    active_worker_window_seconds === 300 && amount(hashrate) && amount(best) &&
    Array.isArray(workers) && workers.length <= Math.min(250,connected));
  return {connected,active_workers,hashrate,accepted,best,workers:workers.map(w => worker(w,site))};
}

// Concatenate stable regional groups. Compute a local offset only for groups
// intersecting the requested global page, even for a large single address.
async function liveView(read, sites, address, offset) {
  const results = await Promise.allSettled(sites.map(async site => {
    const data = await read(site,'miners/'+address);
    return {site,data:checkLive(data,address,site)};
  }));
  const ready = values(results);
  const sum = key => countValue(ready.reduce((n,r) => n + BigInt(r.data[key]), 0n));
  const out = {address,connected:sum('connected'),active_workers:sum('active_workers'),
    active_worker_window_seconds:300,hashrate:ready.reduce((n,r) => n+r.data.hashrate,0),accepted:sum('accepted'),
    best:Math.max(...ready.map(r => r.data.best)),
    regions:ready.map(({site,data}) => ({site_id:site.site_id,label:site.label,hashrate:data.hashrate})),
    coverage:{reporting:ready.length,total:sites.length},workers:[]};
  for (const {site,data} of ready) {
    if (offset >= data.connected) { offset -= data.connected; continue; }
    const count = Math.min(250-out.workers.length, data.connected-offset);
    let rows = data.workers.slice(offset,offset+count);
    if (rows.length < count) {
      const page = await read(site,'miners/'+address+'/workers?offset='+offset);
      requireData(Array.isArray(page) && page.length <= 250);
      rows = page.slice(0,count).map(row => worker(row,site));
    }
    out.workers.push(...rows);
    if (out.workers.length >= 250) break;
    offset = 0;
  }
  return out;
}

function values(results) {
  const good = results.filter(r => r.status === 'fulfilled').map(r => r.value);
  if (!good.length) throw Object.assign(new Error('No data'),{
    status:results.every(r => r.reason?.status === 400) ? 400 : 503,
  });
  return good;
}

const compare = (a,b) => Buffer.compare(Buffer.from(a),Buffer.from(b));

// Native worker history is ordered by UTF-8 worker name. Fetch only the
// sorted prefix needed for the merged page. Never add rounded difficulty.
async function historyView(read, sites, address, range, offset, now) {
  const [span,duration] = ranges.get(range);
  const start = (Math.floor(now/span)+1)*span-duration;
  const results = await Promise.allSettled(sites.map(async site => {
    const rows = [];
    let more = true;
    while (more && rows.length < offset+50) {
      const url = 'miners/'+address+'/history?range='+range+'&offset='+rows.length;
      const page = await read(site,url);
      requireData(page.start === start && page.span === span && page.duration === duration &&
        page.offset === rows.length && Array.isArray(page.workers) && page.workers.length <= 50 &&
        typeof page.more === 'boolean' && (!page.more || page.workers.length === 50));
      for (const w of page.workers) {
        requireData(printable(w.worker,64) && uint(w.accepted) && amount(w.best) &&
          digits(w.credited_micro) && uint(w.last_bucket) && w.last_bucket >= start &&
          w.last_bucket < start+duration && (!rows.length || compare(rows.at(-1).worker,w.worker)<0));
        rows.push(w);
      }
      more = page.more;
    }
    return {site,rows,more};
  }));
  const ready = values(results);
  const merged = new Map();
  for (const {site,rows} of ready) for (const w of rows) {
    const entry = merged.get(w.worker) || {worker:w.worker,accepted:0,best:0,credited_micro:'0',last_bucket:0,regions:[]};
    entry.accepted = countValue(BigInt(entry.accepted)+BigInt(w.accepted));
    entry.best = Math.max(w.best,entry.best);
    entry.last_bucket = Math.max(w.last_bucket,entry.last_bucket);
    entry.credited_micro = (BigInt(entry.credited_micro)+BigInt(w.credited_micro)).toString();
    entry.regions.push(site.label);
    merged.set(w.worker,entry);
  }
  const rows = [...merged.values()].sort((a,b) => compare(a.worker,b.worker));
  return {span,duration,start,offset,more:rows.length>offset+50 || ready.some(s => s.more),
    coverage:{reporting:ready.length,total:sites.length},workers:rows.slice(offset,offset+50)};
}

export async function minerView(read, sites, address, kind, range, offset, now) {
  if (kind === 'history') return historyView(read,sites,address,range,offset,now);
  if (kind === 'hashrate') {
    const results = await Promise.allSettled(sites.map(async site =>
      checkChart(await read(site,'miners/'+address+'/hashrate?range='+range),range,now)));
    values(results);
    return chart(sites.map(({site_id,label},i) => ({site_id,label,series:results[i].value})),range,now);
  }
  const data = await liveView(read,sites,address,offset);
  return kind === 'workers' ? data.workers : data;
}
