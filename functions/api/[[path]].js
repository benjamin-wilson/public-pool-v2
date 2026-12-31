// Cloudflare Pages only. The native dashboard sends the same relative requests.
const prefix = '/api/v1/';
const fields = {
  range: /^(1h|24h|7d|30d|1y)$/,
  offset: /^(?:[0-9]{1,6}|1000000)$/,
  before: /^[a-fA-F0-9]{64}$/,
  region: /^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$/,
};

function allowed(path, query) {
  if (!path.startsWith(prefix) || path.length + query.length > 512) return false;
  const route = path.slice(prefix.length);
  const miner = /^miners\/[a-zA-Z0-9]{14,90}(?:\/(workers|hashrate|history))?$/.exec(route);
  let params;
  if (miner) {
    params = miner[1] === 'history' ? ['range', 'offset'] : [miner[1] === 'hashrate' ? 'range' : 'offset'];
    params.push('region');
  } else if (route === 'blocks') params = ['before'];
  else if (route === 'hashrate') params = ['range'];
  else if (['pool', 'network', 'federation', 'high-scores'].includes(route)) params = [];
  else return false;
  if (!query) return true;
  const remaining = new Set(params);
  for (const item of query.slice(1).split('&')) {
    const [key, value, extra] = item.split('=');
    if (!remaining.delete(key) || !value || extra !== undefined || !fields[key].test(value)) return false;
  }
  return true;
}

function reply(status, body = '{}') {
  return new Response(body, {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
      'X-Robots-Tag': 'noindex',
      'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'",
      ...(status === 405 ? { Allow: 'GET' } : {}),
    },
  });
}

function originFor(value, self) {
  const target = new URL(value);
  if (target.protocol !== 'https:' || target.username || target.password || target.port ||
      target.hostname === self || target.href !== target.origin + '/' ||
      !/^(?:[a-z0-9-]+\.)+[a-z]{2,63}$/.test(target.hostname)) throw new Error('Bad API origin');
  return target.origin;
}

// A Pages-only rollout can still be talking to an older single-site pool.
// Leave diagnostic counters with that operator, even in worker drill-downs.
async function publicStats(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let size = 0, text = '';
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 1024 * 1024) throw new Error('Oversized statistics');
      text += decoder.decode(value, { stream: true });
    }
  } finally {
    await reader.cancel();
  }
  const data = JSON.parse(text + decoder.decode());
  const strip = (row) => {
    if (!row || typeof row !== 'object') throw new Error('Invalid statistics');
    delete row.rejected;
    delete row.stale;
  };
  strip(data);
  if (Array.isArray(data)) data.forEach(strip);
  if (Array.isArray(data.workers)) data.workers.forEach(strip);
  if (data.run_totals) strip(data.run_totals);
  return JSON.stringify(data);
}

async function read(origin, url, timeout) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch(origin + url.pathname + url.search, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      redirect: 'manual',
      cache: 'no-store',
      signal: controller.signal,
    });
    if (response.status === 200 && /^application\/json(?:;|$)/i.test(response.headers.get('Content-Type') || '')) {
      const stats = /^(?:pool|federation|miners\/[a-zA-Z0-9]{14,90}(?:\/workers)?)$/.test(url.pathname.slice(prefix.length));
      const body = stats ? await publicStats(response) : response.body;
      return { result: reply(200, body), retry: response.headers.get('X-Regional-Reports') === '0' };
    }
    await response.body?.cancel();
    const code = response.status;
    return { result: reply([400, 404, 429, 503].includes(code) ? code : 502), retry: code >= 500 };
  } catch {
    return { result: reply(502), retry: true };
  } finally {
    clearTimeout(timer);
  }
}

export async function onRequest({ request, env }) {
  if (request.method !== 'GET') return reply(405);
  const url = new URL(request.url);
  if (url.pathname === prefix + 'diagnostics') return reply(404);
  if (!allowed(url.pathname, url.search)) return reply(400);

  // Only a second owner-controlled copy of the exact same dashboard is
  // eligible for failover. Never use a regional operator as the backup.
  let primary, backup;
  try {
    primary = originFor(env.POOL_API_ORIGIN, url.hostname);
    if (env.POOL_API_FALLBACK_ORIGIN) {
      backup = originFor(env.POOL_API_FALLBACK_ORIGIN, url.hostname);
      if (primary === backup) return reply(503);
    }
  } catch {
    return reply(503);
  }
  const first = await read(primary, url, backup ? 4500 : 8000);
  if (!backup || !first.retry) return first.result;
  const second = await read(backup, url, 3500);
  if (!second.result.ok || (second.retry && first.result.ok)) {
    await second.result.body?.cancel();
    return first.result;
  }
  await first.result.body?.cancel();
  return second.result;
}
