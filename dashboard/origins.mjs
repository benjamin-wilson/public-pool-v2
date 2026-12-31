import {lookup} from 'node:dns';
import {isIPv4, isIP} from 'node:net';
import {Agent,get} from 'node:https';
import {Agent as LocalAgent,get as localGet} from 'node:http';
import {hash, siteId, requireData} from './regions.mjs';

// The editable table contains no credentials. Use short display labels such
// as US and EU. The Stratum IP is documentation only, never a fetch target.
const header = 'site_id,region,network,stratum_ip,stats_origin,include_stats';
const domain = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;
function checkOrigin(origin) {
  requireData(typeof origin === 'string');
  const host = new URL(origin).hostname;
  requireData(origin === 'https://'+host && host.length <= 253 && domain.test(host) &&
    !['public-pool.io','web.public-pool.io','solo.public-pool.io'].includes(host) &&
    !/\.(?:local|localhost|internal|lan|home|arpa|onion)$/.test(host));
}
// A local transport is a separate, explicit operator grant. The CSV alone
// cannot address a loopback service, change its port or redirect its token.
const localPort = Symbol('approved loopback port');
export function roster(text, env) {
  const local = env.REGION_LOOPBACK || '';
  const [localId,port] = local.split(':');
  if (local) requireData(siteId.test(localId) && localId !== 'all' &&
    /^[1-9][0-9]{3,4}$/.test(port) && Number(port) >= 1024 && Number(port) <= 65535 &&
    local === localId+':'+port);
  const [first,...lines] = text.trim().split(/\r?\n/);
  requireData(text.length <= 16384 && first === header);
  const seen = new Set();
  const sites = [];
  const tokens = new Set();
  for (const line of lines) {
    const fields = line.split(',');
    const [site_id,label,network,ip,origin,enabled] = fields;
    requireData(fields.length === 6 && siteId.test(site_id) && site_id !== 'all' &&
      /^[a-zA-Z0-9][a-zA-Z0-9 .-]{0,19}$/.test(label) && network === 'mainnet' &&
      (!ip || isIP(ip)) && ['0','1'].includes(enabled));
    if (origin === 'local') requireData(site_id === localId && enabled === '1');
    else if (origin) checkOrigin(origin);
    for (const key of ['site:'+site_id,'label:'+label.toLowerCase(),...(origin ? [origin] : [])]) {
      requireData(!seen.has(key));
      seen.add(key);
    }
    if (enabled === '0') continue;
    const token = env['REGION_SCORE_TOKEN_'+site_id.replaceAll('-','_').toUpperCase()] || '';
    requireData(origin && (!token || (typeof token === 'string' && hash.test(token) && !tokens.has(token))));
    if (token) tokens.add(token);
    const site = {site_id,label,network,origin,token};
    if (origin === 'local') site[localPort] = Number(port);
    sites.push(site);
  }
  requireData(sites.length > 0 && sites.length <= 8);
  if (local) requireData(sites.some(s => s[localPort]));
  return sites;
}

// Only owner-selected connection details may appear on the global dashboard.
export function endpoints(env) {
  const result = {};
  for (const key of ['stratum','backup','tls','sv2']) {
    const value = env['REGION_'+key.toUpperCase()+'_ENDPOINT'] || '';
    const [host,port,extra] = value.split(':');
    if (value) requireData(!extra && value === host+':'+port && host.length <= 253 && domain.test(host) &&
      /^[1-9]\d{0,4}$/.test(port) && Number(port) <= 65535);
    result[key+'_endpoint'] = value;
    result[key+'_port'] = value ? Number(port) : 0;
  }
  requireData(result.stratum_port && result.stratum_endpoint !== result.backup_endpoint);
  if (result.sv2_port) {
    result.sv2_authority = env.REGION_SV2_AUTHORITY;
    requireData(typeof result.sv2_authority === 'string' && /^[a-zA-Z0-9]{20,120}$/.test(result.sv2_authority));
  }
  return result;
}

// A vetted hostname may change addresses. Check the actual IPv4 result
// returned to the TLS socket on every new connection. Never follow redirects.
export function publicAddress(ip) {
  if (!isIPv4(ip)) return false;
  const [a,b,c] = ip.split('.').map(Number);
  return !(a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && (b === 168 || (b === 0 && [0,2].includes(c)) || (b === 88 && c === 99))) ||
    (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) ||
    (a === 203 && b === 0 && c === 113));
}
function external(host, options, done) {
  lookup(host,{family:4},(error, ip) => {
    if (error || !publicAddress(ip)) return done(new Error('Unavailable regional origin'));
    done(null,ip,4);
  });
}

const routes = /^(?:federation(?:\/scores)?|network|blocks(?:\?before=[0-9a-f]{64})?|hashrate\?range=(?:1h|24h|7d|30d|1y)|miners\/[A-Za-z0-9]{14,90}(?:\/(?:workers\?offset=\d{1,7}|hashrate\?range=(?:1h|24h|7d|30d|1y)|history\?range=(?:1h|24h|7d|30d|1y)&offset=\d{1,7}))?)$/;
const agent = new Agent({keepAlive:true,maxSockets:32,maxTotalSockets:128,maxFreeSockets:12,timeout:5000});

const loopback = new LocalAgent({keepAlive:true,maxSockets:32,maxFreeSockets:8,timeout:5000});
export function fetchSite(site, path) {
  const port = site[localPort];
  if (port) requireData(site.origin === 'local');
  else checkOrigin(site.origin);
  requireData(typeof path === 'string' && routes.test(path));
  const headers = {Accept:'application/json'};
  if (path === 'federation/scores') {
    requireData(typeof site.token === 'string' && hash.test(site.token));
    headers.Authorization = 'Bearer '+site.token;
  }
  const limit = path.startsWith('miners/') ? 512*1024 :
    path.startsWith('blocks') ? 262144 : path.startsWith('hashrate') ? 131072 : 16384;
  return new Promise((resolve,reject) => {
    const origin = port ? 'http://127.0.0.1:'+port : site.origin;
    const request = (port ? localGet : get)(origin+'/api/v1/'+path, {
      ...(port ? {agent:loopback} : {agent,lookup:external,rejectUnauthorized:true}),
      headers, family:4,
      signal:AbortSignal.timeout(2500), maxHeaderSize:8192,
    }, response => {
      const fail = () => {
        response.destroy();
        reject(Object.assign(new Error('Regional response unavailable'),{status:response.statusCode===400 ? 400 : 503}));
      };
      response.on('error',reject);
      if (response.statusCode !== 200 || !/^application\/json(?:;|$)/i.test(response.headers['content-type'] || '')
        || Number(response.headers['content-length']) > limit) return fail();
      const chunks = [];
      let count = 0;
      response.on('data', chunk => {
        count += chunk.length;
        if (count > limit) return fail();
        chunks.push(chunk);
      });
      response.on('end',() => {
        try {
          if (!response.complete) return fail();
          resolve(JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(chunks))));
        } catch { fail(); }
      });
    });
    request.on('error',reject);
  });
}
