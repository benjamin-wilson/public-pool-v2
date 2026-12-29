// Exercise the Pages gateway without an Internet connection or a running pool.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { onRequest } from '../functions/api/[[path]].js';

const origin = 'https://api.example.org';
const base = 'https://dashboard.example.org/api/v1/';
const miner = 'miners/' + 'a'.repeat(42);

test('public HTML requests the matching version of every script and stylesheet', async () => {
  for (const page of ['index.html', 'terms.html']) {
    const html = await readFile(new URL('../web/' + page, import.meta.url), 'utf8');
    for (const file of page === 'index.html' ? ['app.js', 'particles.js', 'style.css'] : ['style.css']) {
      const contents = await readFile(new URL('../web/' + file, import.meta.url));
      const version = createHash('sha256').update(contents).digest('hex').slice(0, 8);
      assert.ok(html.includes(`"/${file}?v=${version}"`), 'Run python3 scripts/embed.py --update-versions');
    }
  }
});

function request(path, upstream = origin, method = 'GET') {
  return onRequest({
    request: new Request(base + path, { method, headers: { Cookie: 'local=1', Authorization: 'test' } }),
    env: { POOL_API_ORIGIN: upstream },
  });
}

test('only dashboard reads reach the configured origin', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ online: true }, { headers: { 'Set-Cookie': 'private=1' } }));
  for (const path of ['pool', 'network', 'high-scores', 'blocks', 'blocks?before=' + 'a'.repeat(64),
    'hashrate?range=24h', miner, miner + '?offset=0', miner + '/workers?offset=1000000',
    miner + '/hashrate?range=7d', miner + '/history?range=1y&offset=2']) {
    const result = await request(path);
    assert.equal(result.status, 200);
    assert.deepEqual(await result.json(), { online: true });
    assert.equal(result.headers.get('cache-control'), 'no-store');
    assert.equal(result.headers.has('set-cookie'), false);
    const [url, options] = fetch.mock.calls.at(-1).arguments;
    assert.equal(url, origin + '/api/v1/' + path);
    assert.equal(options.redirect, 'manual');
    assert.deepEqual(options.headers, { Accept: 'application/json' });
  }
});

test('Pages ships no operator view and never forwards diagnostics', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', () => assert.fail('unexpected upstream call'));
  for (const path of ['diagnostics', 'diagnostics?range=1h', 'miners/../diagnostics']) {
    const response = await request(path);
    assert.equal(response.status, 404, path);
    assert.equal(await response.text(), '{}');
    assert.equal(response.headers.get('cache-control'), 'no-store');
  }
  for (const path of ['diagnostics/', 'Diagnostics', '%64iagnostics', 'diagnostics.json']) {
    assert.equal((await request(path)).status, 400, path);
  }
  assert.equal(fetch.mock.callCount(), 0);
  for (const filename of ['index.html', 'app.js']) {
    const contents = await readFile(new URL('../web/' + filename, import.meta.url), 'utf8');
    assert.doesNotMatch(contents, /diagnostics|diagnostic-panel|Instance · |id="instance"/i, filename);
  }
});

test('invalid routes, inputs and unconfigured previews never contact an origin', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', () => assert.fail('unexpected upstream call'));
  for (const path of ['../metrics', 'pool?url=https://evil.example', 'blocks?before=abcd', 'pool/x',
    'hashrate?range=1h&range=1h', 'hashrate?range=8d', miner + '?offset=1000001',
    miner + '/history?offset=-1', miner + '/admin', 'miners/a%2fb', '//evil.example']) {
    assert.equal((await request(path)).status, 400, path);
  }
  for (const value of ['', 'http://api.example.org', 'https://dashboard.example.org',
    origin + '/admin', origin + '?query', 'https://127.0.0.1', 'https://user@api.example.org']) {
    assert.equal((await request('pool', value)).status, 503);
  }
  assert.equal((await request('pool', origin, 'POST')).status, 405);
  assert.equal(fetch.mock.callCount(), 0);
});

test('redirects and upstream failures cannot leak private responses', async (t) => {
  for (const status of [200, 301, 400, 404, 429, 500, 503]) {
    const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('private', { status }));
    const result = await request('network');
    assert.equal(result.status, [400, 404, 429, 503].includes(status) ? status : 502);
    assert.equal(await result.text(), '{}');
    fetch.mock.restore();
  }
});
