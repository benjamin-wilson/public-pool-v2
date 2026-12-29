'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium, firefox, webkit } = require('playwright-core');
const [, , url, port, address, screenshots, ipc, zero, engine = 'chrome'] = process.argv;

async function test() {
  const driver = { chrome: chromium, firefox, webkit }[engine];
  const browser = await driver.launch(engine === 'chrome' ? { channel: 'chrome' } : {});
  try {
    const page = await browser.newPage({
      viewport: { width: 1280, height: 920 },
      locale: 'en-US',
      reducedMotion: 'no-preference',
    });
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('request', (r) => {
      if (new URL(r.url()).origin !== url) errors.push('Off-site request from dashboard');
    });
    // Exercise the copy buttons without writing to the operator's clipboard.
    await page.addInitScript(() => {
      // Count actual draws of the decorative canvas, separately from the chart.
      window.framesDrawn = 0;
      for (const [type, method] of [
        [window.WebGL2RenderingContext, 'drawArraysInstanced'],
        [window.CanvasRenderingContext2D, 'clearRect'],
      ]) {
        if (!type) continue;
        const draw = type.prototype[method];
        type.prototype[method] = function (...args) {
          if (this.canvas.id === 'particles') window.framesDrawn++;
          return draw.apply(this, args);
        };
      }
      Object.defineProperty(navigator, 'clipboard', {
        value: {
          writeText: async (text) => {
            window.copiedText = text;
          },
        },
      });
    });
    const frames = () => page.evaluate(() => window.framesDrawn);
    async function moving() {
      await page.waitForFunction((before) => window.framesDrawn >= before + 4, await frames());
    }
    async function still() {
      const before = await frames();
      assert.ok(before > 0, 'A static view should still draw the background');
      await page.waitForTimeout(220);
      assert.equal(await frames(), before, 'Background should be paused');
    }
    async function layout(name) {
      await page.evaluate(
        () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true)))),
      );
      const overflows = await page.evaluate(() =>
        [
          document.documentElement,
          ...document.querySelectorAll(
            '.scroll, .panel, .access, .connection-line, .lookup-input, header, nav, .panel-top, .totals>div, dialog[open]',
          ),
        ]
          .filter((node) => node.scrollWidth > node.clientWidth + 1)
          .map((node) => [node.parentElement?.id, node.scrollWidth, node.clientWidth]),
      );
      assert.deepEqual(overflows, [], name);
      if (screenshots)
        await page.screenshot({
          path: path.join(screenshots, name + '.png'),
          fullPage: true,
          animations: 'disabled',
        });
    }
    // Use the exact static Pages document against the private fixture. Even
    // with a reachable origin, bookmarked operator routes stay on Overview.
    const privateRequests = [];
    const record = (r) => {
      if (new URL(r.url()).pathname.includes('diagnostic')) privateRequests.push(r.url());
    };
    page.on('request', record);
    await page.route(url + '/', (route) =>
      route.fulfill({ path: path.resolve(__dirname, '../web/index.html'), contentType: 'text/html' }),
    );
    await page.goto(url + '/#diagnostics');
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.includes('Peak'));
    assert.equal(await page.textContent('#status'), 'Online');
    assert.deepEqual(await page.locator('nav a').allTextContents(), ['Overview', 'Blocks']);
    assert.equal(await page.locator('#diagnosticsLink, #diagnostic-panel, #instance').count(), 0);
    assert.equal(await page.getAttribute('#overviewLink', 'aria-current'), 'page');
    assert.equal(await page.title(), 'Solo mining · Public Pool');
    await layout('public-overview');
    await page.click('#blockLink');
    await page.waitForFunction(() => document.querySelector('#blocks-label').textContent === 'Block history');
    await page.waitForSelector('#block-rows td');
    await page.goto(url + '/#/diagnostics');
    await page.waitForSelector('#dashboard');
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.includes('Peak'));
    assert.deepEqual(privateRequests, []);
    page.off('request', record);
    await page.unroute(url + '/');
    await page.goto(url + '/terms');
    await page.goto(url + '/#miner/' + zero);
    await page.waitForFunction(() =>
      document.querySelector('#empty').textContent.includes('assigned difficulty'),
    );
    await page.waitForSelector('#history-rows td[data-column]');
    assert.match(await page.innerText('#testnet-note'), /no monetary value/);
    assert.match(await page.textContent('#worker-rows'), /No connected workers/);
    assert.equal(await page.textContent('#workers'), '0');
    assert.equal(await page.textContent('#history-rows td[data-column="Worker"]'), 'block');
    assert.equal(await page.textContent('#history-rows td[data-column="Credited difficulty"]'), '0');
    assert.equal(await page.textContent('#history-rows td[data-column="Accepted"]'), '1');
    await layout('disconnected-worker');
    assert.ok(await page.isHidden('#score-panel'));
    assert.ok(await page.isHidden('#donate'));
    await page.goto(url + '/#overview');
    await page.waitForFunction(() => document.querySelector('#accepted').textContent === '2');
    assert.equal(await page.textContent('#status'), 'Online');
    assert.equal(await page.textContent('#title'), 'Public Pool');
    assert.equal(await page.textContent('#fee-label'), 'No fees');
    assert.equal(await page.textContent('#tcp-url'), 'stratum+tcp://127.0.0.1:' + port);
    assert.equal(await page.locator('#tls-line').isHidden(), true);
    assert.equal(await page.locator('#sv2-line').isHidden(), true);
    assert.ok(await page.isHidden('#sv2-key-line'));
    assert.equal(await page.locator('#connection').isVisible(), true);
    assert.equal(await page.textContent('#workers'), '1');
    assert.match(await page.textContent('#stats-scope'), /share credit in the last 5 minutes/);
    assert.equal(await page.textContent('#block-rows .tag'), 'accepted');
    assert.match(await page.textContent('#block-rows'), /50\.00000000 BTC/);
    await page.waitForSelector('#score-rows time');
    assert.equal(await page.locator('#score-rows tr').count(), 2);
    assert.deepEqual(await page.locator('#score-rows bdi').allTextContents(), ['Bitaxe', 'Bitaxe']);
    assert.equal(await page.locator('#score-rows .rank').first().textContent(), '1');
    assert.equal((await page.textContent('#score-rows')).includes(address), false);
    for (const [id, text] of [
      ['donate-ln', 'public_pool@strike.me'],
      ['donate-chain', 'bc1q99n3pu025yyu0jlywpmwzalyhm36tg5u37w20d'],
    ]) {
      assert.equal(await page.textContent('#' + id), text);
      await page.click('[data-copy="' + id + '"]');
      assert.equal(await page.evaluate(() => window.copiedText), text);
    }
    await page.waitForFunction(() => [...document.querySelectorAll('#donate img')].every(img => img.naturalWidth > 0));
    await page.evaluate(() => window.scrollTo(0, 0));
    await layout('overview');
    await page.click('[data-copy="tcp-url"]');
    assert.equal(await page.evaluate(() => window.copiedText), 'stratum+tcp://127.0.0.1:' + port);
    await page.click('[data-copy="login-format"]');
    assert.equal(await page.evaluate(() => window.copiedText), '<BTC address>.<worker name>');
    const firstHash = await page.locator('#block-rows code').first().getAttribute('title');
    await page.locator('#block-rows .hash').first().click();
    assert.equal(await page.evaluate(() => window.copiedText), firstHash);
    await moving();
    await page.evaluate(() => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await still();
    await page.evaluate(() => {
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await moving();
    const lost = await page.evaluate(() => {
      const sky = document.querySelector('#particles');
      if (sky.dataset.renderer !== 'webgl2') return false;
      const ext = sky.getContext('webgl2').getExtension('WEBGL_lose_context');
      ext?.loseContext();
      return Boolean(ext);
    });
    if (lost) {
      await page.waitForSelector('#particles[data-renderer="2d"]');
      await moving();
    }
    await page.click('#motion');
    assert.equal(await page.locator('#motion').getAttribute('aria-pressed'), 'false');
    await still();
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#status').textContent === 'Online');
    assert.equal(await page.locator('#motion').getAttribute('aria-pressed'), 'false');
    assert.equal(await page.getAttribute('#particles', 'data-renderer'), '2d');
    await still();
    await page.click('#motion');
    await moving();
    if (lost) assert.equal(await page.getAttribute('#particles', 'data-renderer'), 'webgl2');
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.waitForSelector('#motion[aria-pressed="false"]', { state: 'attached' });
    assert.ok(await page.isHidden('#motion'));
    await still();
    await page.click('#connect');
    assert.equal(await page.inputValue('#endpoint'), 'stratum+tcp://127.0.0.1:' + port);
    assert.equal(await page.locator('#secure').isHidden(), true);
    assert.match(await page.textContent('#payout'), /full block reward/);
    assert.match(await page.textContent('#connect-network'), /Private regtest/);
    assert.match(await page.textContent('#bind-help'), /stratum.listen/);
    assert.match(await page.textContent('#username-help'), /Enter a valid regtest address/);
    await page.click('.close');
    await page.getByRole('button', { name: '1h', exact: true }).click();
    await page.waitForFunction(() =>
      document.querySelector('#plot canvas').getAttribute('aria-label').includes('1h. Peak'),
    );
    await page.hover('#plot canvas');
    assert.match(await page.textContent('#cursor'), /H\/s/);
    await page.focus('#plot canvas');
    await page.keyboard.press('Home');
    assert.match(await page.textContent('#cursor'), /· 0 H\/s/);
    await page.keyboard.press('Escape');
    assert.match(await page.textContent('#cursor'), /2 accepted in 1h/);
    await page.setViewportSize({ width: 390, height: 844 });
    await layout('mobile');
    await page.click('#block-rows a[title="' + address + '"]');
    await page.waitForSelector('#worker-rows span');
    await page.waitForSelector('#history-rows td[data-column]');
    assert.equal(await page.textContent('#selected'), address);
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.includes('Peak'));
    await page.focus('#plot canvas');
    await page.keyboard.press('End');
    assert.doesNotMatch(await page.textContent('#cursor'), /Live/);
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#connection').isHidden(), true);
    assert.equal(
      await page.evaluate(() => document.querySelector('#stats-scope').nextElementSibling.id),
      'worker-panel',
    );
    assert.equal(await page.textContent('#history-rows td[data-column="Credited difficulty"]'), '0.000001');
    assert.equal(await page.textContent('#history-rows td[data-column="Worker"]'), 'workshop');
    assert.equal(await page.textContent('#history-range'), '· 1h');
    assert.equal(await page.locator('#history-pages').isHidden(), true);
    assert.equal(await page.locator('#live-pages').isHidden(), true);
    assert.equal(await page.locator('#worker-rows tr').count(), 2);
    assert.equal(await page.textContent('#workers'), '1');
    assert.deepEqual((await page.locator('#worker-rows .worker-state').allTextContents()).sort(),
      ['Active', 'Awaiting credit']);
    assert.match(await page.textContent('#worker-rows'), /<b>south<\/b>/);
    assert.equal(await page.locator('#worker-rows b').count(), 0);
    const wide = page.locator('#worker-rows td[data-column="Difficulty"] button', { hasText: '50E' });
    assert.equal(await wide.getAttribute('title'), '50,000,000,000,000,000,000.000001');
    await wide.click();
    assert.equal(await page.textContent('#feedback'), '50,000,000,000,000,000,000.000001');
    assert.equal(await page.locator('#feedback').isVisible(), true);
    await layout('mobile-workers');
    await page.setViewportSize({ width: 320, height: 710 });
    await wide.click();
    assert.ok(await page.locator('#feedback').evaluate((node) => {
      const rect = node.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth && rect.height < 60;
    }));
    await layout('narrow-workers');
    await page.click('#connect');
    assert.equal(await page.inputValue('#username'), address + '.worker1');
    assert.match(await page.textContent('#username-help'), /use this regtest address/);
    await layout('narrow-dialog');
    await page.press('body', 'Escape');
    await page.click('#diagnosticsLink');
    await page.waitForSelector('#lanes span');
    assert.equal(await page.locator('#feedback').isHidden(), true);
    assert.match(await page.textContent('#lanes'), /2 connections/);
    assert.match(await page.textContent('#services'), /Healthy/);
    assert.match(await page.textContent('#services'), /Latest job/);
    if (ipc) {
      assert.match(await page.textContent('#services'), /Mining IPC\s*Connected/);
      assert.match(await page.textContent('#services'), /IPC notifications\s*2/);
    }
    assert.match(await page.textContent('#sessions'), /Closed after login/);
    assert.match(await page.textContent('#worker-activity'), /Connected workers\s*2/);
    assert.match(await page.textContent('#worker-activity'), /Credited in last 5 minutes\s*1/);
    assert.match(await page.textContent('#worker-activity'), /No submissions\s*1/);
    assert.match(await page.textContent('#sessions'), /Write timeout/);
    assert.equal(await page.locator('#sv2-details').isHidden(), true);
    assert.match(await page.textContent('#rejections'), /Unknown job ID/);
    assert.match(await page.textContent('#rejections'), /Previous block tip/);
    assert.match(await page.textContent('#admission'), /Ready/);
    assert.match(await page.textContent('#login-errors'), /Address or network/);
    assert.match(await page.textContent('#login-timeouts'), /Incomplete message/);
    assert.match(await page.textContent('#first-shares'), /Waiting now/);
    assert.match(await page.textContent('#invalid-shares'), /Version bits/);
    await layout('narrow-diagnostics');
    await page.click('#blockLink');
    await page.waitForSelector('#block-rows td');
    await layout('narrow-blocks');
    await page.fill('#address', 'not-a-mining-address');
    await page.press('#address', 'Enter');
    await page.waitForSelector('#notice');
    assert.match(await page.textContent('#notice'), /Bitcoin payout address/);
    await page.fill('#address', address);
    await page.getByRole('button', { name: 'My Miners' }).click();
    await page.waitForSelector('#worker-rows span');
    await page.route('**/hashrate?*', (route) => route.fulfill({ status: 503, body: '{}' }));
    await page.getByRole('button', { name: '7d' }).click();
    await page.waitForFunction(() =>
      document.querySelector('#notice').textContent.includes('Historical data'),
    );
    assert.equal(await page.textContent('#status'), 'Online');
    assert.equal(await page.textContent('#accepted'), '1');
    // Simulate a busy server in this browser only. These fixtures are
    // excluded from the executable and exercise long labels and large rates.
    await page.unroute('**/hashrate?*');
    const pool = await page.evaluate(async () => (await fetch('/api/v1/pool')).json());
    let advertisedTLS = 'secure.example.org:4333';
    let v2only = false;
    const authority = '9a' + 'x'.repeat(49);
    const v2host = 'stratum2+tcp://mining.example.org:34254';
    const v2url = v2host + '/' + authority;
    const scores = [
      {rank: 1, best: 5e19, difficulty_micro: '50000000000000000000000001', device: 'Bitaxe', at: 1767233000},
      {rank: 2, best: 4e19, difficulty_micro: '', device: '<img src=x onerror=alert()>', at: 0},
      {rank: 3, best: 1.35e15, difficulty_micro: '', device: '', at: 0},
    ];
    await page.route('**/api/v1/high-scores', route => route.fulfill({ json: scores }));
    let liveRate = 2.14e17;
    let creditedWorkers = 21901;
    await page.route('**/api/v1/pool', (route) =>
      route.fulfill({
        json: {
          ...pool,
          network: 'mainnet',
          instance: 'Example pool',
          stratum_endpoint: v2only ? '' : 'public.example.org:3333',
          tls_endpoint: advertisedTLS,
          sv2_endpoint: advertisedTLS ? 'mining.example.org:34254' : '',
          sv2_authority: authority,
          sv2_port: 15336,
          sv2_host: '192.0.2.18',
          profile: 'server',
          fee_bps: 75,
          fee_address: 'operator-test',
          stratum_host: '192.0.2.18',
          tls_host: '192.0.2.18',
          tls_port: v2only ? 0 : 14333,
          stratum_port: v2only ? 0 : 3333,
          connected: 50000,
          active_workers: creditedWorkers,
          active_worker_window_seconds: 300,
          miners: 16047,
          hashrate: liveRate,
          hashrate_window_seconds: 323,
          hashrate_60s: 2.417e17,
          accepted: 168902341,
          rejected: 2976,
          best: 5e19,
          stale: 588,
        },
      }),
    );
    await page.route('**/api/v1/network', (route) =>
      route.fulfill({
        json: {
          height: 1000211,
          reward: 317714622,
          transactions: 2500,
          difficulty: 2.695953529101131e67,
          difficulty_micro: ((65535n << 208n) * 1000000n).toString(),
          bits: '01010000',
          target: '1'.padStart(64, '0'),
        },
      }),
    );
    const start = Math.floor(Date.now() / 600000) * 600 - 143 * 600;
    const points = Array.from({ length: 144 }, (_, i) => [
      start + 600 * i,
      (170 + 12 * Math.sin(i * 0.21) + 4 * Math.cos(i * 0.89) + 0.2 * i) * 1e15,
      1000000 + i,
    ]);
    // The newest interval is still filling. Its raw rate can be very low
    // or the interval can be entirely absent at a minute boundary.
    points[142][1] = 2.01e17;
    points[143][1] = 1.2e15;
    let historyReads = 0;
    await page.route('**/api/v1/hashrate?*', (route) => {
      historyReads++;
      const short = new URL(route.request().url()).searchParams.get('range') === '1h';
      return route.fulfill({ json: short
        ? { span: 60, duration: 3600, start, points: [[start + 58 * 60, 2e17, 17]], best: 0 }
        : { span: 600, duration: 86400, start, points, best: 0 } });
    });
    await page.route('**/api/v1/blocks*', (route) => route.fulfill({ json: [] }));
    await page.goto(url + '/');
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.includes('Peak'));
    assert.equal(await page.textContent('#fee-label'), '0.75% fee');
    assert.equal(await page.locator('#instance').count(), 0);
    assert.equal(await page.title(), 'Solo mining · Public Pool');
    assert.equal(await page.textContent('#tcp-url'), 'stratum+tcp://public.example.org:3333');
    assert.equal(await page.textContent('#tls-url'), 'stratum+ssl://secure.example.org:4333');
    assert.equal(await page.textContent('#sv2-url'), v2host);
    await page.click('[data-copy="sv2-url"]');
    assert.equal(await page.evaluate(() => window.copiedText), v2host);
    assert.equal(await page.textContent('#sv2-key'), authority);
    await page.click('[data-copy="sv2-key"]');
    assert.equal(await page.evaluate(() => window.copiedText), authority);
    await page.waitForSelector('#score-rows tr:nth-child(3)');
    assert.equal(await page.locator('#score-rows img').count(), 0);
    assert.match(await page.textContent('#score-rows'), /<img/);
    assert.equal(await page.textContent('#score-rows .exact'), '50E');
    assert.equal(await page.getAttribute('#score-rows .exact', 'title'), '50,000,000,000,000,000,000.000001');
    assert.equal(await page.locator('#score-rows time').last().textContent(), '—');
    assert.equal(await page.locator('#testnet-note').isHidden(), true);
    assert.match(await page.textContent('#rate'), /214 PH\/s/);
    assert.equal(await page.textContent('#rate-average'), '5m 23s average');
    assert.match(await page.textContent('#rate-minute'), /Last 60s\s+241\.7 PH\/s/);
    const total = points.reduce((sum, row) => sum + row[2], 0).toLocaleString('en-US');
    assert.ok((await page.textContent('#cursor')).includes(total + ' accepted in 24h'));
    await page.focus('#plot canvas');
    await page.keyboard.press('End');
    assert.equal(await page.textContent('#cursor'), 'Live · 5m 23s average · 214 PH/s');
    await page.keyboard.press('ArrowLeft');
    assert.match(await page.textContent('#cursor'), /· 201 PH\/s$/);
    await page.keyboard.press('End');
    const reads = historyReads;
    liveRate = 2.21e17;
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.endsWith('221 PH/s'));
    assert.equal(historyReads, reads, 'live updates must not add a history query');
    await page.getByRole('button', { name: '1h', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.includes('17 accepted in 1h'));
    await page.focus('#plot canvas');
    await page.keyboard.press('End');
    assert.equal(await page.textContent('#cursor'), 'Live · last 60s · 241.7 PH/s');
    await page.keyboard.press('ArrowLeft');
    assert.match(await page.textContent('#cursor'), /· 200 PH\/s$/);
    liveRate = 2.14e17;
    await page.getByRole('button', { name: '24h', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('#cursor').textContent.includes('accepted in 24h'));
    assert.equal(await page.textContent('#workers'), '21,901');
    creditedWorkers = undefined;
    await page.waitForFunction(() => document.querySelector('#workers').textContent === '—');
    assert.match(await page.textContent('#stats-scope'), /active worker count is unavailable/);
    creditedWorkers = 0;
    await page.waitForFunction(() => document.querySelector('#workers').textContent === '0');
    creditedWorkers = 21901;
    await page.waitForFunction(() => document.querySelector('#workers').textContent === '21,901');
    assert.equal(await page.textContent('#accepted'), '168.9M');
    assert.equal(await page.textContent('#best'), '50E');
    assert.equal(await page.textContent('#difficulty'), '2.696e+67');
    assert.match(
      await page.getAttribute('#difficulty', 'title'),
      /26,959,535,291,011,309,493.*nBits 01010000/,
    );
    await page.click('#accepted button');
    assert.equal(await page.textContent('#feedback'), '168,902,341 accepted shares');
    for (const width of [320, 390, 761, 900, 1024, 1440]) {
      await page.setViewportSize({ width, height: 920 });
      await layout('server-fixture-' + width);
      const wrapped = await page.evaluate(() =>
        [...document.querySelectorAll('.totals strong, .totals h2')]
          .filter((n) => n.clientHeight > parseFloat(getComputedStyle(n).lineHeight) + 2)
          .map((n) => n.textContent.trim()),
      );
      assert.deepEqual(wrapped, [], String(width));
    }
    await page.click('#connect');
    assert.equal(await page.inputValue('#tls'), 'stratum+ssl://secure.example.org:4333');
    assert.equal(await page.textContent('#sv2'), v2url);
    assert.equal(await page.textContent('#authority'), authority);
    await page.click('[data-copy="authority"]');
    assert.equal(await page.evaluate(() => window.copiedText), authority);
    await page.setViewportSize({ width: 320, height: 660 });
    await layout('sv2-setup');
    assert.match(await page.textContent('#payout'), /0.75%/);
    assert.equal(await page.locator('#bind-help').isHidden(), true);
    // A previous server has no TLS display setting. Retain its LAN address.
    advertisedTLS = undefined;
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#tls-url').textContent.includes('14333'));
    assert.equal(await page.textContent('#tls-url'), 'stratum+ssl://192.0.2.18:14333');
    assert.equal(await page.textContent('#sv2-url'), 'stratum2+tcp://192.0.2.18:15336');
    assert.equal(await page.textContent('#sv2-key'), authority);
    await page.route('**/api/v1/diagnostics', async (route) => {
      const response = await route.fetch();
      const current = await response.json();
      await route.fulfill({ json: { ...current, sv2_capacity: 1000,
        sv2: { ...current.sv2, sockets: 2, standard: 1, extended: 3, accepted: 12345, last_sent: 4, last_us: 2560,
          rejections: {...current.sv2.rejections, duplicate: 17, invalid: 2},
          invalid_shares: {...current.sv2.invalid_shares, ntime: 2} }
      } });
    });
    await page.click('#diagnosticsLink');
    await page.waitForSelector('#sv2-stats dd');
    assert.match(await page.textContent('#sv2-stats'), /Extended channels3/);
    assert.match(await page.textContent('#sv2-stats'), /12,345/);
    assert.match(await page.textContent('#sv2-stats'), /2.56 ms/);
    assert.match(await page.textContent('#sv2-rejections'), /Duplicate17/);
    assert.match(await page.textContent('#sv2-invalid'), /Timestamp2/);
    await layout('sv2-diagnostics');
    v2only = true;
    advertisedTLS = 'unused';
    await page.goto(url + '/');
    await page.waitForSelector('#sv2-url');
    assert.equal(await page.locator('#tcp-line').isHidden(), true);
    assert.equal(await page.locator('#tls-line').isHidden(), true);
    await page.click('#connect');
    assert.equal(await page.textContent('#protocol-label'), 'Stratum V2');
    for (const id of ['plain', 'secure', 'v1-password', 'bind-help']) {
      assert.equal(await page.locator('#' + id).isHidden(), true);
    }
    assert.equal(await page.textContent('#sv2'), v2url);
    await layout('sv2-only');
    await page.click('.close');
    scores.length = 0;
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#score-rows').textContent.includes('No scores'));
    await page.unroute('**/api/v1/high-scores');
    await page.route('**/api/v1/high-scores', route => route.fulfill({status: 503, json: {}}));
    await page.reload();
    await page.waitForFunction(() => document.querySelector('#score-rows').textContent.includes('unavailable'));
    await page.waitForFunction(() => document.querySelector('#status').textContent === 'Online');
    assert.equal(await page.getAttribute('footer a[target="_blank"]', 'href'), 'https://github.com/benjamin-wilson/public-pool-v2');
    await page.click('footer a[href="/terms"]');
    await page.waitForSelector('.terms-header');
    assert.equal(await page.textContent('h1'), 'Terms of Service');
    assert.equal(await page.textContent('.terms-header p'), 'Effective June 20, 2026');
    assert.equal(await page.locator('.terms-card section').count(), 9);
    assert.equal(await page.getAttribute('.terms-card a', 'href'), 'https://github.com/benjamin-wilson/public-pool-v2');
    await layout('terms-mobile');
    await page.click('.terms-home');
    await page.waitForSelector('#hero');
    await page.goto(url + '/#/terms');
    await page.waitForSelector('.terms-header');
    await page.setViewportSize({width: 1240, height: 900});
    await layout('terms-desktop');
    assert.deepEqual(errors, []);
    console.log(
      `PASS ${engine} overview, copy actions, keyboard chart, background motion, pause, ` +
        (lost ? 'GPU loss recovery, ' : '') +
        'history, scores, donations, terms, blocks, diagnostics, outage and TLS/SV2/fee layouts at 320–1440px',
    );
  } finally {
    await browser.close();
  }
}
test().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
