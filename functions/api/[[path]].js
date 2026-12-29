// Cloudflare Pages only. The native dashboard sends the same relative requests.
const prefix = '/api/v1/';
const fields = {
  range: /^(1h|24h|7d|30d|1y)$/,
  offset: /^(?:[0-9]{1,6}|1000000)$/,
  before: /^[a-fA-F0-9]{64}$/,
};

function allowed(path, query) {
  if (!path.startsWith(prefix) || path.length + query.length > 512) return false;
  const route = path.slice(prefix.length);
  const miner = /^miners\/[a-zA-Z0-9]{14,90}(?:\/(workers|hashrate|history))?$/.exec(route);
  let params;
  if (miner) {
    params = miner[1] === 'history' ? ['range', 'offset'] : [miner[1] === 'hashrate' ? 'range' : 'offset'];
  } else if (route === 'blocks') params = ['before'];
  else if (route === 'hashrate') params = ['range'];
  else if (['pool', 'network', 'high-scores'].includes(route)) params = [];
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

export async function onRequest({ request, env }) {
  if (request.method !== 'GET') return reply(405);
  const url = new URL(request.url);
  if (url.pathname === prefix + 'diagnostics') return reply(404);
  if (!allowed(url.pathname, url.search)) return reply(400);

  // The upstream comes only from project configuration. Never forward browser
  // credentials, arbitrary paths, query parameters or redirects.
  let origin;
  try {
    const target = new URL(env.POOL_API_ORIGIN);
    if (target.protocol !== 'https:' || target.username || target.password || target.port ||
        target.hostname === url.hostname || target.href !== target.origin + '/' ||
        !/^(?:[a-z0-9-]+\.)+[a-z]{2,63}$/.test(target.hostname)) return reply(503);
    origin = target.origin;
  } catch {
    return reply(503);
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(origin + url.pathname + url.search, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      redirect: 'manual',
      cache: 'no-store',
      signal: controller.signal,
    });
    if (response.status === 200 && /^application\/json(?:;|$)/i.test(response.headers.get('Content-Type') || '')) {
      return reply(200, response.body);
    }
    await response.body?.cancel();
    return reply([400, 404, 429, 503].includes(response.status) ? response.status : 502);
  } catch {
    return reply(502);
  } finally {
    clearTimeout(timer);
  }
}
