'use strict';
const assert = require('node:assert/strict');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const path = require('node:path');
const { chromium, firefox, webkit } = require('playwright-core');
const engine = process.argv[2] || 'chrome';
const output = process.argv[3];
const driver = {chrome:chromium,firefox,webkit}[engine];

async function run() {
  const { server } = await import('../dashboard/reader.mjs');
  const { fixture, login } = await import('./region-fixture.mjs');
  const state = fixture();
  state.now-=52;
  await state.refresh();
  const http = server(state.reader);
  http.listen(0,'127.0.0.1');
  await once(http,'listening');
  const origin = 'http://127.0.0.1:' + http.address().port;
  let browser;
  try {
    browser = await driver.launch(engine === 'chrome' ? {channel:'chrome'} : {});
    const page = await browser.newPage({viewport:{width:1380,height:1080}, locale:'en-US',
      reducedMotion:'reduce', timezoneId:'UTC'});
    const errors = [];
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>errors.push(String(e)));
    page.on('console',msg=>{if (msg.type()==='error') errors.push(msg.text())});
    await page.route('**/*',route => {
      const u = new URL(route.request().url());
      if (u.origin !== origin) { errors.push('unexpected external request'); return route.abort(); }
      if (u.pathname.startsWith('/api/')) return route.continue();
      const asset = u.pathname === '/' ? 'index.html' : u.pathname.slice(1);
      if (!/^(index\.html|app\.js|particles\.js|style\.css|logo\.svg|qr-code-[a-z-]+\.svg)$/.test(asset))
        return route.fulfill({status:204,body:''});
      return route.fulfill({path:path.join('web',asset),headers:{
        'Content-Security-Policy':"default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
      }});
    });
    async function shot(name) {
      // Playwright's WebKit capture injects a stylesheet into the document.
      // Enforce the real self-only policy in that engine without screenshots.
      if (output && engine !== 'webkit') {
        await fs.mkdir(output,{recursive:true});
        await page.screenshot({path:path.join(output,engine+'-'+name+'.png'),caret:'initial'});
      }
    }
    await page.clock.setFixedTime(new Date(state.now*1000));
    await page.goto(origin+'/');
    const legend = page.locator('#region-legend button');
    await legend.nth(1).waitFor();
    await page.locator('#score-rows .region-tag').first().waitFor();
    assert.match(await page.innerText('#region-status'),/2 of 2/);
    assert.equal(await page.locator('#score-rows tr').count(),10);
    const scores = await state.reader.query('/api/v1/high-scores');
    assert.ok(scores.every((s,i) => i === 0 || scores[i-1].best >= s.best));
    assert.equal(await page.locator('#block-rows .region-tag').count(),2);
    assert.match(await page.innerText('#rate'),/50\s*PH\/s/);
    assert.match(await legend.nth(0).innerText(),/32\s*PH\/s/);
    assert.match(await legend.nth(1).innerText(),/18\s*PH\/s/);
    assert.notEqual(await legend.nth(0).evaluate(e=>getComputedStyle(e,'::before').borderTopColor),
      await legend.nth(1).evaluate(e=>getComputedStyle(e,'::before').borderTopColor));
    assert.match(await page.innerText('#backup-url'),/backup-solo\.example\.org:3333/);
    await page.locator('#connect').click();
    assert.equal(await page.locator('#backup-endpoint').inputValue(),await page.innerText('#backup-url'));
    await page.keyboard.press('Escape');
    await page.locator('#connect').blur();
    await page.waitForFunction(()=>!document.querySelector('#work-note').disabled);
    assert.deepEqual(await page.locator('#dashboard .totals h2').allTextContents().then(a=>a.map(s=>s.trim())),
      ['Active workers','Best difficulty','Accepted shares','Work since block','Avg. block interval']);
    const headline = () => page.locator('#round-work,#block-interval').allTextContents();
    const expected = await headline();
    assert.match(expected[0], /B$/);
    assert.equal(expected[1], '129 days');
    assert.match(await page.innerText('#interval-note'),/52\.13 PH\/s/);
    await page.locator('#work-note').click();
    assert.match(await page.innerText('#metric-detail'), /#961,215/);
    await page.locator('#interval-note').press('Enter');
    assert.match(await page.innerText('#metric-detail'), /difficulty/);
    await page.locator('#interval-note').press('Space');
    await page.locator('#metric-detail').waitFor({state:'hidden'});
    await page.locator('#interval-note').blur();
    await page.mouse.move(0,0);
    assert.equal(await page.locator('#rejected, #stale').count(),0);
    await shot('overview');
    await page.locator('#dashboard .panel.totals').evaluate(e=>e.scrollIntoView({block:'start'}));
    await shot('chart');

    // A credited rate of 2^32 H/s represents one unit of difficulty per second.
    // Give older buckets twice the rate so a bad join is easy to detect.
    const workChecks = await page.evaluate(() => {
      const end = Date.UTC(2026,11,31,15,20)/1000;
      const sample = (span, count, factor, time=end) => {
        const start = Math.floor(time/span)*span - (count-1)*span;
        const points = Array.from({length:count},(_,i)=>[start+i*span,factor*2**32,1]);
        points.at(-1)[1] = 1e60;
        return {span,start,duration:span*count,points};
      };
      const day = sample(600,144,1);
      const joins = [3600,86400].map(span => {
        const older = sample(span,60,2);
        const join = Math.ceil(day.start/span)*span;
        const value = recordedWork({at:join-2*span-1},day,older);
        return value.covered && value.first === join-2*span && value.work === 4*span+end-join;
      });
      const old = sample(86400,60,2,end-86400);
      const stale = recordedWork({at:end-4*86400},day,old);
      const win = {at:end-3601};
      const hour = recordedWork(win,day,null);
      const full = hourRate(day);
      const earlier = recordedWork(null,day,null);
      day.regions = [{points:day.points.slice(0,-2)}];
      const gap = recordedWork(win,day,null);
      return {joins,stale:!stale.covered && stale.work === 143*600,
        full,work:hour.work,gap:!gap.covered && hourRate(day)===null,unknown:!earlier.covered,
        short:intervalLabel(0.001),year:intervalLabel(31557600)};
    });
    assert.deepEqual(workChecks,{joins:[true,true],stale:true,full:2**32,work:3600,gap:true,
      unknown:true,short:'<1 sec',year:'1 year'});

    // A candidate must be accepted to start a new round. An orphan restores the previous one.
    const firstSite = state.reader.sites[0];
    const candidate = {...firstSite.blocks.rows[0],status:'submitting',height:961224,
      at:state.now-1,hash:'1'.repeat(64)};
    firstSite.blocks.rows.unshift(candidate);
    await page.evaluate(()=>refresh(true));
    assert.deepEqual(await headline(),expected);
    candidate.status='accepted';
    await page.evaluate(()=>refresh(true));
    assert.deepEqual(await headline(),['—',expected[1]]);
    assert.equal(await page.innerText('#work-note'),'New round');
    candidate.status='orphaned';
    await page.evaluate(()=>refresh(true));
    assert.deepEqual(await headline(),expected);
    firstSite.blocks.rows.shift();

    // Inspect real pixels at 2x without grid lines underneath. A path must
    // not paint over missing intervals or connect isolated measurements.
    const pixels = await page.evaluate(() => {
      const sample = document.createElement('canvas');
      sample.width = 840;
      sample.height = 260;
      const ctx = sample.getContext('2d');
      ctx.scale(2,2);
      const ink = (x,y) => [...ctx.getImageData(x*2,y*2,1,1).data];
      const west = {color:traceColors[0], data:[80,80,null,80,80,null,null,50,null]};
      const east = {color:traceColors[1], data:[null,null,null,30,30,30,null,null,null]};
      const render = lines => plotRegions(ctx,lines,0,i=>20+48*i,v=>118-v,false);
      render([west,east]);
      const result = {
        amber:ink(44,52), low:ink(44,102), above:ink(44,12), gap:ink(116,68),
        blue:ink(236,97), isolated:ink(356,68), below:ink(356,105), line:ink(188,38),
      };
      ctx.clearRect(0,0,420,130);
      render([east]);
      return {...result,hidden:ink(44,52),solo:ink(236,97)};
    });
    const {amber,low,above,gap,blue,isolated,below,line,hidden,solo} = pixels;
    assert.ok(amber[0] > amber[2] && amber[3] > low[3] && amber[3] > 16);
    assert.ok(blue[2] > blue[0] && blue[3] > 12 && solo[3] >= blue[3]);
    assert.ok(isolated[3] > 150 && line[3] > 200 && line[0] > line[2]);
    for (const p of [above,gap,below,hidden]) assert.equal(p[3],0);
    const plot = page.locator('#plot canvas');
    await plot.press('Home');
    assert.match(await plot.getAttribute('aria-label'),/US .*EU /);
    await plot.press('ArrowRight');
    await plot.press('Escape');
    await legend.nth(0).click();
    assert.equal(await legend.nth(0).getAttribute('aria-pressed'),'false');
    assert.deepEqual(await headline(),expected);
    await shot('one-region');
    assert.match(await page.innerText('#rate'),/50\s*PH\/s/);
    await legend.nth(0).click();
    for (const label of ['1h','7d','30d','1y','24h']) {
      await page.locator('.segments button',{hasText:label}).click();
      await page.waitForFunction(label=>historyData?.duration ===
        ({'1h':3600,'24h':86400,'7d':604800,'30d':2592000,'1y':31536000})[label], label);
      assert.deepEqual(await headline(),expected);
    }
    for (const width of [320,390,768,1280]) {
      await page.setViewportSize({width,height:900});
      await page.waitForFunction(() => document.documentElement.scrollWidth <= innerWidth+1);
      if (width === 390) {
        await page.locator('#dashboard .totals').evaluate(e=>e.scrollIntoView({block:'start'}));
        await shot('mobile-metrics');
        await page.locator('.chart').evaluate(e=>e.scrollIntoView({block:'start'}));
        await shot('mobile');
      }
    }
    // An imported win predates the first retained share at this installation.
    // Keep the observed start visible instead of claiming a complete round.
    for (const s of state.reader.sites) {
      s.blocks.rows[0].at -= 15*86400;
      const older = s.charts.get('30d').data;
      older.points = older.points.filter(([at])=>at>=state.now-4*86400);
    }
    await page.reload();
    await page.waitForFunction(()=>document.querySelector('#work-note').textContent.startsWith('From '));
    assert.equal(await page.innerText('#work-label'),'Recorded work');
    assert.equal(await page.innerText('#block-interval'),expected[1]);
    await page.locator('#dashboard .totals').evaluate(e=>e.scrollIntoView({block:'start'}));
    await shot('recorded');
    await page.locator('#address').fill(login);
    await page.locator('#lookup button[type=submit]').click();
    await page.locator('#worker-rows .region-tag').first().waitFor();
    assert.equal(await page.locator('#worker-rows tr').count(),1);
    assert.equal(await page.locator('#dashboard .totals > div:visible').count(),3);
    assert.equal(await page.locator('#block-interval').isVisible(),false);
    assert.equal(state.calls.some(([id,uri])=>id==='de-01' && uri.startsWith('miners/')),false);
    await page.selectOption('#region-choice','all');
    await page.locator('#worker-rows .region-tag').nth(1).waitFor();
    await page.locator('#history-rows .region-tag').first().waitFor();
    assert.match(await page.innerText('#history-rows'),/US \+ EU/);
    assert.match(await page.innerText('#rate'),/5\s*TH\/s/);
    assert.doesNotMatch(await page.innerText('#worker-panel'),/rejected|stale/i);
    assert.equal(await page.locator('#worker-rows tr').first().locator('td').count(),7);
    await shot('workers');
    await page.goto(origin+'/#overview');
    await page.locator('#region-choice').waitFor();
    const mark = state.calls.length;
    state.now+=30;
    await state.refresh();
    await page.selectOption('#region-choice','de-01');
    await page.locator('#address').fill(login);
    await page.locator('#lookup button[type=submit]').click();
    await page.locator('#worker-rows .region-tag').first().waitFor();
    assert.deepEqual(await page.locator('#worker-rows .region-tag').allTextContents(),['EU']);
    assert.equal(state.calls.slice(mark).some(([id,uri])=>id==='us-01' && uri.startsWith('miners/')),false);
    state.offline.add('de-01');
    state.now+=20;
    await page.clock.setFixedTime(new Date(state.now*1000));
    await state.refresh();
    const afterFailure=state.calls.length;
    await page.locator('.segments button',{hasText:'7d'}).click();
    await page.waitForFunction(()=>document.querySelector('#worker-rows').textContent.includes('No current worker report'));
    assert.equal(await page.innerText('#workers'),'—');
    assert.equal(state.calls.slice(afterFailure).some(([,uri])=>uri.startsWith('miners/')),false);
    await page.goto(origin+'/#overview');
    await page.waitForFunction(()=>document.querySelector('#region-status').textContent.includes('1 of 2'));
    await legend.nth(1).waitFor();
    assert.match(await legend.nth(1).innerText(),/—/);
    assert.match(await page.innerText('#rate'),/32\s*PH\/s/);
    await page.waitForFunction(()=>document.querySelector('#interval-note').textContent==='Partial coverage');
    assert.deepEqual(await headline(),['—','—']);
    await shot('partial');
    assert.deepEqual(errors,[]);
    console.log('PASS '+engine+' shaded traces, gaps, isolated points, legend, keyboard, five ranges, round work, hour estimate, imported wins, reorgs, 320–1380px, worker privacy and partial coverage');
  } finally {
    if (browser) await browser.close();
    http.closeAllConnections();
    http.close();
  }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
