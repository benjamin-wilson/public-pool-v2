'use strict';
const operator = globalThis.poolOperator;
const el = (id) => document.getElementById(id);
const set = (id, value) => {
  el(id).textContent = value;
};
const fmt = (n) => (n == null ? '—' : n.toLocaleString());
const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumSignificantDigits: 4 });
// Above trillions, use the same SI prefixes as miner firmware. Keep an
// unambiguous exponent for values beyond yotta and tiny regtest targets.
const significant = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });
function diff(n) {
  if (n >= 1e90) return '∞';
  if (n >= 1e27 || (n > 0 && n < 0.0001)) return n.toExponential(3);
  for (const [scale, suffix] of [
    [1e24, 'Y'],
    [1e21, 'Z'],
    [1e18, 'E'],
    [1e15, 'P'],
  ]) {
    if (n >= scale) return significant.format(n / scale) + suffix;
  }
  return compact.format(n || 0);
}
const btc = (n) => (n / 1e8).toFixed(8) + ' BTC';
const ago = (n) =>
  n < 60
    ? Math.max(n, 0) + 's'
    : n < 3600
      ? Math.floor(n / 60) + 'm'
      : n < 86400
        ? Math.floor(n / 3600) + 'h ' + Math.floor((n % 3600) / 60) + 'm'
        : Math.floor(n / 86400) + 'd';
const now = () => Math.floor(Date.now() / 1000);
const shortHash = (hash) => hash.slice(0, 10) + '…' + hash.slice(-8);
const labels = ['H/s', 'kH/s', 'MH/s', 'GH/s', 'TH/s', 'PH/s', 'EH/s', 'ZH/s', 'YH/s'];
const magnitude = (n) => Math.min(labels.length - 1, Math.floor(Math.log10(Math.max(n, 1)) / 3));
function rate(n) {
  if (n >= 1e27) return n.toExponential(3) + ' H/s';
  const i = magnitude(n);
  return (n / 1000 ** i).toLocaleString(undefined, { maximumFractionDigits: 2 }) + ' ' + labels[i];
}
async function get(path, signal) {
  if (pool?.coverage && selectedSite && path.startsWith('miners/'))
    path += (path.includes('?') ? '&' : '?') + 'region=' + encodeURIComponent(selectedSite);
  const result = await fetch('/api/v1/' + path, { signal });
  if (!result.ok)
    throw new Error(
      result.status === 400 ? 'Check the payout address and Bitcoin network.' : 'Data unavailable',
    );
  return result.json();
}
function textTag(tag, value, cls) {
  const node = document.createElement(tag);
  node.textContent = value;
  if (cls) node.className = cls;
  return node;
}
function rows(id, records, columns, empty) {
  const body = el(id);
  body.replaceChildren();
  if (!records.length) {
    const td = body.insertRow().insertCell();
    td.colSpan = columns;
    td.textContent = empty;
  }
  const headings = Array.from(body.closest('table').querySelectorAll('th'), (th) => th.textContent);
  for (const row of records) {
    const tr = body.insertRow();
    for (const [index, v] of row.entries()) {
      const cell = tr.insertCell();
      cell.dataset.column = headings[index];
      cell.append(v);
    }
  }
}
let view = 'overview',
  range = '24h',
  address = '',
  offset = 0,
  historyOffset = 0;
const blockCursors = [];
let oldestBlock = '';
let renderedBlocks = '';
let historyData,
  lastHistory = 0,
  pool,
  controller;
const canvas = document.querySelector('#plot canvas');
let inspection = null;
const chartTime = new Intl.DateTimeFormat(undefined, {
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});
const chartDate = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
function averageLabel(seconds) {
  return Number.isInteger(seconds)
    ? Math.floor(seconds / 60) + 'm ' + String(seconds % 60).padStart(2, '0') + 's average'
    : '5–6 min average';
}
// History includes the open interval at its full denominator. A cached
// partial total cannot be prorated accurately using the browser's clock.
// Keep its share count, but plot an explicitly labelled live pool rate.
function livePoint(span) {
  if (!historyData || address || !pool) return null;
  if (span === 60 && Number.isFinite(pool.hashrate_60s))
    return { value: pool.hashrate_60s, window: 'last 60s' };
  if (!Number.isFinite(pool.hashrate)) return null;
  return { value: pool.hashrate, window: averageLabel(pool.hashrate_window_seconds) };
}
// A shared dashboard has a local-only default for payout searches. Only an
// explicit selection sends the address to additional regional operators.
let selectedSite = '';
let selectedAddress = '';
let minerRegions = [];
const hiddenSites = new Set();
const regionChoice = el('region-choice');
function updateRegions(p) {
  const active = !!p.coverage && Array.isArray(p.regions);
  el('region-picker').hidden = !active || p.regions.length < 2 || view === 'pplns';
  el('region-status').hidden = !active;
  if (!active) { selectedSite = selectedAddress = ''; return; }
  if (selectedAddress !== address) {
    selectedAddress = address;
    selectedSite = '';
  }
  const items = p.regions.map((r) => [r.site_id, r.label]);
  items.push(['all', 'All regions']);
  const key = JSON.stringify(items);
  if (regionChoice.dataset.items !== key) {
    regionChoice.dataset.items = key;
    regionChoice.replaceChildren(...items.map(([id, label]) => new Option(label, id)));
  }
  if (!items.some(([id]) => id === selectedSite)) selectedSite = items[0][0];
  regionChoice.value = selectedSite;
  const c = p.coverage;
  const messages = [c.reporting + ' of ' + c.total + (c.total === 1 ? ' region reporting' : ' regions reporting')];
  for (const site of p.regions) {
    if (!site.reporting) messages.push(site.label + (site.last_seen ? ' last updated ' + ago(now()-site.last_seen) + ' ago' : ' unavailable'));
    else if (!site.online) messages.push(site.label + ' syncing');
    else if (site.storage_ok === false) messages.push(site.label + ' history may be delayed');
  }
  if (c.tip_disagreement) messages.push('Regions are working on different tips');
  if (c.warming) messages.push('Hashrate window filling after restart');
  if (!c.scores_current && !address) messages.push('High scores may be incomplete');
  if (!c.blocks_current && !address) messages.push('Block history may be incomplete');
  set('region-status', messages.join(' · '));
  el('region-status').classList.toggle('partial', c.reporting < c.total || c.tip_disagreement || p.regions.some(r => !r.online));
}

regionChoice.onchange = () => {
  selectedSite = regionChoice.value;
  if (!address) return;
  offset = historyOffset = lastHistory = 0;
  minerRegions = [];
  inspection = historyData = null;
  el('history-rows').replaceChildren();
  el('worker-rows').replaceChildren();
  for (const id of ['rate', 'workers', 'best', 'accepted']) set(id, '—');
  draw();
  refresh(true);
};

function withRegion(node, region) {
  if (!region) return node;
  const wrap = textTag('span', '', 'region-item');
  wrap.append(node, textTag('small', region, 'region-tag'));
  return wrap;
}

const traceColors = ['#ffbf52','#70ceff','#61dfb2','#c2a4ff','#ff8991','#f4a2df','#bbe477','#a8b8ff'];
function regionSeries(count, start, span) {
  const list = historyData?.regions;
  const panel = el('region-legend');
  panel.hidden = !list?.length;
  el('interval').classList.toggle('multiple', !panel.hidden);
  if (panel.hidden) return [];
  const latest = address ? minerRegions : pool.regions;
  const traces = list.map((region) => {
    const data = Array(count).fill(null);
    for (const [time, n] of region.points) {
      const i = (time-start)/span;
      if (Number.isInteger(i) && i >= 0 && i < count) data[i] = n;
    }
    const source = latest?.find((r) => r.site_id === region.site_id);
    const current = !address && span === 60 ? source?.hashrate_60s : source?.hashrate;
    data[count-1] = Number.isFinite(current) ? current : null;
    const index = pool.regions.findIndex((r) => r.site_id === region.site_id);
    return { id:region.site_id, label:region.label, data, color:traceColors[Math.max(0,index)] };
  });
  if (traces.every((t) => hiddenSites.has(t.id))) hiddenSites.clear();
  const key = JSON.stringify(traces.map(({id,label,color}) => [id,label,color]));
  if (panel.dataset.series !== key) {
    panel.dataset.series = key;
    panel.replaceChildren(...traces.map((t) => {
      const button = textTag('button', '', 'region-button');
      button.type = 'button';
      button.style.setProperty('--trace', t.color);
      button.append(textTag('span', t.label), textTag('strong', ''));
      button.onclick = () => {
        if (hiddenSites.has(t.id)) hiddenSites.delete(t.id);
        else if (traces.some((other) => t.id !== other.id && !hiddenSites.has(other.id))) hiddenSites.add(t.id);
        draw();
      };
      return button;
    }));
  }
  traces.forEach((trace, i) => {
    trace.button = panel.children[i];
    trace.button.setAttribute('aria-pressed', String(!hiddenSites.has(trace.id)));
    trace.button.disabled = traces.length === 1;
  });
  return traces;
}

// Close each run separately. A missing report is a gap, even in the fill.
function shadeRegion(ctx, {data, color}, x, y, single) {
  const line = new Path2D(), area = new Path2D();
  const bottom = y(0);
  let high = bottom;
  data.forEach((value, i) => {
    if (value === null) return;
    const px = x(i), py = y(value);
    const first = data[i-1] == null, last = data[i+1] == null;
    if (first && last) {
      line.moveTo(px - 0.5, py);
      line.lineTo(px + 0.5, py);
      return;
    }
    high = Math.min(high, py);
    if (first) {
      line.moveTo(px, py);
      area.moveTo(px, bottom);
    } else line.lineTo(px, py);
    area.lineTo(px, py);
    if (last) {
      area.lineTo(px, bottom);
      area.closePath();
    }
  });
  if (high < bottom) {
    // Scale the fade to each region so a smaller site's color stays visible.
    const fill = ctx.createLinearGradient(0, high, 0, bottom);
    fill.addColorStop(0, color + '61');
    fill.addColorStop(0.4, color + (single ? '36' : '24'));
    fill.addColorStop(0.8, color + (single ? '13' : '06'));
    fill.addColorStop(1, color + '00');
    ctx.fillStyle = fill;
    ctx.fill(area);
  }
  return line;
}

function plotRegions(ctx, visible, index, x, y, inspect) {
  // Draw every area before the strokes. Neither series obscures the other
  // when they cross, and the chart never stacks regional hashrates.
  ctx.save();
  ctx.globalAlpha = Math.min(1, Math.sqrt(2 / visible.length));
  const lines = visible.map(t => shadeRegion(ctx, t, x, y, visible.length === 1));
  ctx.globalAlpha = 1;
  if (inspect) {
    ctx.strokeStyle = '#9eafc9';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x(index), 10);
    ctx.lineTo(x(index), y(0));
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.lineCap = ctx.lineJoin = 'round';
  visible.forEach(({color}, i) => {
    ctx.save();
    if (visible.length <= 3) {
      const scale = ctx.getTransform().a;
      ctx.shadowBlur = 12 * scale;
      ctx.shadowOffsetY = 4 * scale;
      ctx.shadowColor = color + 'bf';
    }
    ctx.strokeStyle = '#121d2e88';
    ctx.lineWidth = 4;
    ctx.stroke(lines[i]);
    ctx.restore();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke(lines[i]);
  });
  for (const {data, color} of visible) {
    if (data[index] === null) continue;
    const px = x(index), py = y(data[index]);
    ctx.beginPath();
    ctx.arc(px, py, 7, 0, 2 * Math.PI);
    ctx.fillStyle = color + '30';
    ctx.fill();
    ctx.beginPath();
    ctx.arc(px, py, 4, 0, 2 * Math.PI);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.strokeStyle = '#162436';
    ctx.lineWidth = 1.6;
    ctx.stroke();
  }
  ctx.restore();
}

function drawRegions(ctx, traces, index, x, y, stamp) {
  const labels = [], visible = [];
  let sum = 0, available = 0;
  for (const t of traces) {
    const n = t.data[index];
    const value = n === null ? '—' : rate(n);
    if (t.button.lastChild.textContent !== value) t.button.lastChild.textContent = value;
    if (hiddenSites.has(t.id)) continue;
    visible.push(t);
    if (n !== null) { sum += n; available++; }
    labels.push(t.label + ' ' + value);
  }
  plotRegions(ctx, visible, index, x, y, inspection != null);
  const caption = stamp + ' · ' + (available ? rate(sum) : 'No report') +
    (available && available < labels.length ? ' reported' : labels.length > 1 ? ' total' : '');
  set('cursor', caption);
  canvas.setAttribute('aria-label', caption + ' · ' + labels.join(' · '));
}

function draw(pointer) {
  const { width: w, height: h } = canvas.getBoundingClientRect();
  if (!w || !h) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = w * scale;
  canvas.height = h * scale;
  const ctx = canvas.getContext('2d');
  ctx.scale(scale, scale);
  const { span, duration, points } = historyData || { span: 600, duration: 86400, points: [] };
  const start = historyData?.start ?? Math.floor(now() / span) * span - duration + span;
  const count = duration / span;
  const values = new Array(count).fill(0);
  for (const [time, n] of points) {
    const i = Math.floor((time - start) / span);
    if (i >= 0 && i < count) values[i] = n;
  }
  const live = livePoint(span);
  const last = count - 1;
  if (live) values[last] = live.value;
  const liveLabel = live ? 'Live · ' + live.window + ' · ' + rate(live.value) : '';
  const traces = regionSeries(count, start, span);
  const peak = traces.length
    ? Math.max(0, ...traces.filter((t) => !hiddenSites.has(t.id)).map((t) => Math.max(0, ...t.data)))
    : Math.max(...values, 0);
  const unit = magnitude(peak);
  // Round the scale up to a readable step, keeping even isolated peaks visible.
  const rawStep = (peak * 1.06) / 4;
  const multiple = 10 ** Math.floor(Math.log10(rawStep || 1));
  const top = Math.ceil((rawStep / multiple) * 2) * multiple * 2;
  const left = top ? 67 : traces.length ? 8 : 2,
    right = w - (traces.length ? 8 : 5),
    bottom = h - 25;
  const x = (i) => left + ((right - left) * i) / (count - 1);
  const y = (n) => bottom - ((bottom - 10) * n) / (top || 1);
  ctx.lineWidth = 1;
  ctx.font = '11px -apple-system, sans-serif';
  for (let i = 0; i < 5; i++) {
    const level = 10 + ((bottom - 10) * i) / 4;
    ctx.strokeStyle = '#374a62';
    ctx.beginPath();
    ctx.moveTo(left, level);
    ctx.lineTo(right, level);
    ctx.stroke();
    if (top) {
      ctx.fillStyle = '#a5b7cf';
      ctx.fillText(
        +((top * (4 - i)) / 4 / 1000 ** unit).toPrecision(3) + ' ' + labels[unit],
        0,
        level + 4,
        left - 6,
      );
    }
  }
  const ticks = w < 410 ? 3 : 5;
  for (let t = 0; t < ticks; t++) {
    const i = Math.round((t * (count - 1)) / (ticks - 1));
    const date = new Date(1000 * (start + span * i));
    const stamp = (duration > 86400 ? chartDate : chartTime).format(date);
    const current = (live || (traces.length && address)) && i === last;
    ctx.fillStyle = current ? '#61dfb2' : '#a5b7cf';
    ctx.textAlign = t === 0 ? 'left' : t === ticks - 1 ? 'right' : 'center';
    ctx.fillText(current ? 'Live' : stamp, x(i), h - 3, ((right - left) / (ticks - 1)) * 0.73);
  }
  el('empty').hidden = !!top;
  const emptyText = points.some((p) => p[1] > 0)
    ? 'Waiting for this interval to close'
    : points.some((p) => p[2] > 0)
      ? 'Blocks accepted, but no shares met the assigned difficulty.'
      : 'No shares in this period';
  set('empty', historyData ? emptyText : 'Waiting for history');
  canvas.setAttribute(
    'aria-label',
    top ? 'Hashrate over ' + range + '. Peak ' + rate(peak) + '. ' + liveLabel : 'No recorded hashrate over ' + range,
  );
  set('interval', historyData ? ago(span) + ' average' : 'No history');
  const accepted = points.reduce((sum, p) => sum + p[2], 0);
  set(
    'cursor',
    historyData
      ? fmt(accepted) + ' accepted in ' + range + (peak ? ' · Peak ' + rate(peak) : '')
      : 'Local time',
  );
  if (traces.length) {
    if (pointer != null) {
      inspection = Math.round(Math.max(0, Math.min(1, (pointer-left)/(right-left))) * last);
    }
    const i = inspection == null ? last : Math.min(inspection, last);
    const date = new Date((start + span*i)*1000);
    const stamp = i === last ? 'Live' : chartDate.format(date) + ' ' + chartTime.format(date);
    drawRegions(ctx, traces, i, x, y, stamp);
    if (!top) set('empty', traces.some(t => t.data.some(n => n !== null)) ? 'No credited work in view' : 'No regional data');
    return;
  }
  if (!top) return;
  ctx.beginPath();
  values.forEach((n, i) => (i ? ctx.lineTo(x(i), y(n)) : ctx.moveTo(x(i), y(n))));
  ctx.lineJoin = 'round';
  ctx.lineWidth = 2;
  ctx.strokeStyle = '#ffbf52';
  ctx.stroke();
  ctx.lineTo(right, bottom);
  ctx.lineTo(left, bottom);
  ctx.closePath();
  const fill = ctx.createLinearGradient(0, 0, 0, bottom);
  fill.addColorStop(0, '#ffb44157');
  fill.addColorStop(1, '#ffb44105');
  ctx.fillStyle = fill;
  ctx.fill();
  if (pointer != null) {
    inspection = Math.round(Math.max(0, Math.min(1, (pointer - left) / (right - left))) * (count - 1));
  }
  const i = inspection == null ? (live ? last : values.indexOf(peak)) : Math.min(inspection, last);
  if (inspection != null) {
    ctx.strokeStyle = '#9eafc9';
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x(i), 10);
    ctx.lineTo(x(i), bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    const date = new Date((start + span * i) * 1000);
    const label = live && i === last
      ? liveLabel
      : chartDate.format(date) + ' ' + chartTime.format(date) + ' · ' + rate(values[i]);
    set('cursor', label);
    canvas.setAttribute('aria-label', label);
  }
  ctx.beginPath();
  ctx.arc(x(i), y(values[i]), 3.5, 0, 2 * Math.PI);
  ctx.fillStyle = live && i === last ? '#61dfb2' : '#ffbf52';
  ctx.fill();
  ctx.strokeStyle = '#1c2b3f';
  ctx.lineWidth = 1.5;
  ctx.stroke();
}
canvas.addEventListener('pointermove', (e) => draw(e.offsetX));
canvas.addEventListener('pointerdown', (e) => draw(e.offsetX));
function stopInspecting() {
  inspection = null;
  draw();
}
canvas.addEventListener('pointerleave', stopInspecting);
canvas.addEventListener('blur', stopInspecting);
canvas.addEventListener('keydown', (e) => {
  if (!historyData) return;
  if (e.key === 'Escape') return stopInspecting();
  const last = historyData.duration / historyData.span - 1;
  const pos = inspection ?? last;
  const step = { ArrowLeft: pos - 1, ArrowRight: pos + 1, Home: 0, End: last }[e.key];
  if (step == null) return;
  e.preventDefault();
  inspection = Math.max(0, Math.min(step, last));
  draw();
});
new ResizeObserver(() => draw()).observe(canvas);
let scoreRequest, lastScores = 0, renderedScores = '';
function showScores(scores) {
  if (!Array.isArray(scores) || scores.length > 10) throw new Error('Invalid high scores');
  const key = JSON.stringify(scores);
  // Keep focus and text selection intact when only the relative times change.
  if (key !== renderedScores) {
    const records = scores.map((score, i) => {
      const when = document.createElement('time');
      if (score.at) {
        const date = new Date(score.at * 1000);
        when.dateTime = date.toISOString();
        when.title = date.toLocaleString();
      }
      const units = score.difficulty_micro;
      const best = units === 'infinite' ? '∞' : difficultyCell(units === '0' ? '' : units, diff(score.best));
      return [
        textTag('span', String(i + 1), 'rank'),
        best,
        withRegion(textTag('bdi', score.device || 'Unknown'), score.region),
        when,
      ];
    });
    rows('score-rows', records, 4, 'No scores yet. The first accepted share will appear here.');
    renderedScores = key;
  }
  el('score-rows').querySelectorAll('time').forEach((time, i) => {
    const at = scores[i].at;
    time.textContent = at ? ago(now() - at) + ' ago' : '—';
  });
}
async function refreshScores(force) {
  if (el('score-panel').hidden || (!force && (scoreRequest || now() - lastScores < 15))) return;
  scoreRequest?.abort();
  const request = (scoreRequest = new AbortController());
  const timer = setTimeout(() => request.abort(), 9000);
  try {
    const data = await get('high-scores', request.signal);
    if (request !== scoreRequest) return;
    showScores(data);
    lastScores = now();
  } catch {
    if (request !== scoreRequest) return;
    renderedScores = '';
    rows('score-rows', [], 4, 'High scores are temporarily unavailable.');
  } finally {
    clearTimeout(timer);
    if (request === scoreRequest) scoreRequest = null;
  }
}
function showBlocks(blocks) {
  const size = view === 'blocks' ? 20 : 5;
  const visible = blocks.slice(0, size);
  oldestBlock = blocks.length > size ? blocks[size - 1].hash : '';
  set('block-page', 'Page ' + (blockCursors.length + 1));
  el('block-pages').hidden = view !== 'blocks' || (!blockCursors.length && !oldestBlock);
  el('newer').disabled = !blockCursors.length;
  el('older').disabled = !oldestBlock;
  // Keep the focused link or selected hash intact through background refreshes.
  const signature = JSON.stringify(visible);
  if (signature === renderedBlocks) return;
  renderedBlocks = signature;
  rows(
    'block-rows',
    visible.map((b) => {
      const worker = textTag('a', b.worker);
      worker.href = '#miner/' + encodeURIComponent(b.address);
      worker.title = b.address;
      if (b.region) worker.onclick = () => {
        selectedAddress = b.address;
        selectedSite = pool?.regions?.find(r => r.label === b.region)?.site_id || '';
      };
      const hash = textTag('code', shortHash(b.hash));
      hash.title = b.hash;
      const copy = document.createElement('button');
      copy.className = 'hash';
      copy.setAttribute('aria-label', 'Copy block hash for height ' + b.height);
      copy.append(hash);
      copy.onclick = async () => {
        try {
          await navigator.clipboard.writeText(b.hash);
          feedback('Block hash copied');
        } catch {
          hash.textContent = b.hash;
          window.getSelection().selectAllChildren(hash);
          feedback('Hash selected. Use your device’s Copy command.');
        }
      };
      return [
        fmt(b.height),
        new Date(b.at * 1000).toLocaleString(),
        withRegion(worker, b.region),
        btc(b.reward),
        copy,
        textTag(
          'span',
          b.status,
          b.status === 'accepted' ? 'tag up' : b.status === 'orphaned' ? 'tag orphan' : 'tag',
        ),
      ];
    }),
    6,
    blockCursors.length ? 'No older blocks.' : 'No blocks found yet.',
  );
}
function showWorkers(miner) {
  // Active miners see their live sessions first. After disconnect, keep
  // the historical charts and saved work above the empty live list.
  const panel = el('worker-panel');
  const after = el(miner.connected ? 'stats-scope' : 'history-panel');
  if (panel.previousElementSibling !== after) after.after(panel);
  el('live-pages').hidden = !offset && miner.connected <= 250;
  el('next').disabled = offset + 250 >= miner.connected;
  el('previous').disabled = !offset;
  rows(
    'worker-rows',
    miner.workers.map((w) => {
      const label = textTag('span', '');
      label.append(textTag('bdi', w.worker));
      if (typeof w.active === 'boolean') {
        const state = w.active ? 'Active' : w.last_credited_share ? 'No recent credit' : 'Awaiting credit';
        label.append(textTag('small', state, w.active ? 'worker-state credited' : 'worker-state'));
      }
      const protocol = w.protocol === 'sv2-extended' ? 'SV2 Extended'
        : w.protocol === 'sv2-standard' ? 'SV2 Standard' : w.tls ? 'V1 TLS' : 'V1 TCP';
      label.title = w.agent + ' · ' + protocol + ' · ' + w.session;
      return [
        withRegion(label, w.region),
        rate(w.hashrate),
        difficultyCell(w.difficulty_micro, diff(w.difficulty)),
        diff(w.best),
        fmt(w.accepted),
        w.last_share ? ago(now() - w.last_share) + ' ago' : '—',
        ago(now() - w.connected_at),
      ];
    }),
    7,
    'No connected workers for this address.',
  );
}
function workUnits(micro) {
  const whole = BigInt(micro) / 1000000n;
  const fraction = micro.padStart(6, '0').slice(-6).replace(/0+$/, '');
  const decimal = (1.1).toLocaleString().replace(/\p{Number}/gu, '');
  return whole.toLocaleString() + (fraction ? decimal + fraction : '');
}
function difficultyCell(micro, label) {
  if (!micro) return label;
  const exact = workUnits(micro);
  if (!label && exact.length <= 15) return exact;
  if (label === exact) return label;
  const button = textTag('button', label || diff(Number(micro) / 1e6), 'exact');
  button.title = exact;
  button.setAttribute('aria-label', exact);
  button.onclick = () => feedback(exact);
  return button;
}
function showHistory(data) {
  el('history-pages').hidden = !historyOffset && !data?.more;
  el('history-prev').disabled = !historyOffset;
  el('history-next').disabled = !data?.more;
  set('history-range', '· ' + range);
  rows(
    'history-rows',
    (data?.workers || []).map((w) => {
      const mean = rate((Number(w.credited_micro) * 4294.967296) / data.duration);
      const interval = new Date(w.last_bucket * 1000);
      const start = textTag(
        'span',
        interval.toLocaleString(undefined, {
          month: 'short',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        }),
      );
      start.title = 'Start of the last ' + ago(data.span) + ' interval with an accepted share';
      return [withRegion(w.worker, w.regions?.join(' + ')), mean, fmt(w.accepted), difficultyCell(w.credited_micro), diff(w.best), start];
    }),
    6,
    data ? 'No work recorded for this address in the selected period.' : 'Worker history is unavailable.',
  );
}
// The chart contains credited work divided by the full bucket length.
// Use those original rates, never the replacement live point or legend state.
const hashesPerDifficulty = 2 ** 32;
const estimate = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 3 });
function intervalLabel(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '—';
  if (seconds < 1) return '<1 sec';
  const units = [[31557600, 'year'], [86400, 'day'], [3600, 'hour'], [60, 'min'], [1, 'sec']];
  const [size, unit] = units.find(([size]) => seconds >= size);
  const count = Number((seconds / size).toPrecision(3));
  if (count >= 1e9) return count.toExponential(2).replace('e+', 'e') + ' yr';
  if (count >= 10000) return diff(count) + ' yr';
  return estimate.format(count) + ' ' + unit + (count !== 1 && size >= 3600 ? 's' : '');
}

function hourRate(day) {
  // Match V1's six closed ten-minute buckets. Do not project missing time.
  const end = day.start + day.duration - day.span;
  const lastHour = s => s.points.filter(([at]) => at >= end - 3600 && at < end);
  const samples = lastHour(day);
  if (samples.length !== 6 || day.regions?.some(s => lastHour(s).length !== 6)) return null;
  return samples.reduce((sum, [,value]) => sum + value, 0) / 6;
}

function recordedWork(block, day, older) {
  // Join at a whole hour or UTC midnight. Never count the same interval
  // at two resolutions, or include the bucket containing the winning share.
  let seam = day.start;
  if (older) {
    const join = Math.ceil(day.start / older.span) * older.span;
    // A cached daily snapshot may still contain yesterday's open bucket.
    if (join > older.start + older.duration - older.span) older = null;
    else seam = join;
  }
  const end = day.start + day.duration - day.span;
  let work = 0, first = null;
  let covered = !!block && block.at >= (older || day).start;
  function take(series, from, until) {
    const {span} = series;
    const start = block ? Math.max(from, (Math.floor(block.at / span) + 1) * span) : from;
    if (start >= until) return;
    const inRange = ([at]) => at >= start && at < until;
    const points = series.points.filter(inRange);
    const count = (until - start) / span;
    if (points.length < count || series.regions?.some(s => s.points.filter(inRange).length < count))
      covered = false;
    for (const [at, value] of points) {
      first ??= at;
      work += value * span / hashesPerDifficulty;
    }
  }
  if (older) take(older, older.start, seam);
  take(day, seam, end);
  return {work, first, covered, end};
}

// These are pool totals only. Cache the extra range for longer rounds,
// including a short retry delay when history is unavailable.
const poolCharts = new Map();
const estimateRanges = {
  '24h': [600, 86400, 300],
  '30d': [3600, 2592000, 1800],
  '1y': [86400, 31536000, 1800],
};
function validPoolChart(data, key) {
  const [span, duration] = estimateRanges[key];
  if (data?.span !== span || data.duration !== duration || !Number.isSafeInteger(data.start) ||
      data.start < 0 || data.start % span) return false;
  const valid = ({points}) => Array.isArray(points) && points.length <= duration / span &&
    points.every(([at, v], i) => Number.isSafeInteger(at) && at % span === 0 && at >= data.start &&
      at < data.start + duration && (!i || at > points[i-1][0]) && Number.isFinite(v) && v >= 0 && v <= 1e90);
  if (!valid(data)) return false;
  if (!pool.coverage) return !data.regions;
  const count = pool.regions.length;
  return data.coverage?.reporting === count && data.coverage.total === count && data.regions?.length === count &&
    data.regions.every((r, i) => r.available && r.site_id === pool.regions[i].site_id && valid(r));
}

async function poolChart(key, signal) {
  const scope = JSON.stringify([pool.network, pool.regions?.map(r => r.site_id)]);
  const cached = poolCharts.get(key);
  if (cached?.scope === scope && cached.until > now() && (key !== range || cached.data === historyData))
    return cached.data;
  const data = key === range ? historyData : await get('hashrate?range=' + key, signal).catch(() => null);
  if (signal.aborted) return null;
  if (!validPoolChart(data, key)) {
    poolCharts.set(key, {scope, data:null, until:now() + 30});
    return null;
  }
  const next = data.start + data.duration;
  const until = Math.min(now() + estimateRanges[key][2], Math.max(now() + 30, next));
  poolCharts.set(key, {scope, data, until});
  return data;
}

function metric(id, value, note, detail = '') {
  set(id === 'work' ? 'round-work' : 'block-interval', value);
  set(id + '-note', note);
  const button = el(id + '-note');
  button.title = detail;
  button.disabled = !detail;
  if (button.getAttribute('aria-expanded') === 'true') {
    if (!detail) button.setAttribute('aria-expanded','false');
    el('metric-detail').hidden = !detail;
    set('metric-detail',detail);
  }
}

function clearEstimates(note) {
  set('work-label','Work since block');
  metric('work','—',note);
  metric('interval','—',note);
}

for (const id of ['work-note','interval-note']) {
  const button = el(id);
  button.onclick = () => {
    const open = button.getAttribute('aria-expanded') !== 'true';
    el('work-note').setAttribute('aria-expanded','false');
    el('interval-note').setAttribute('aria-expanded','false');
    button.setAttribute('aria-expanded',String(open));
    set('metric-detail',open ? button.title : '');
    el('metric-detail').hidden = !open;
  };
}

async function poolEstimates(network, blocks, signal) {
  const c = pool.coverage;
  set('run-note', c ? 'Current regional runs' : 'Since restart');
  if (c && (c.reporting !== c.total || c.tip_disagreement || pool.regions.some(r => !r.online))) {
    poolCharts.clear();
    return clearEstimates('Partial coverage');
  }
  if (!pool.online || pool.storage_ok === false || pool.local_ok === false || pool.missed_shares) {
    poolCharts.clear();
    return clearEstimates('History unavailable');
  }
  const day = await poolChart('24h', signal);
  if (signal.aborted) return;
  if (!day) return clearEstimates('History unavailable');
  const speed = hourRate(day);
  const difficulty = network?.difficulty;
  const validDifficulty = Number.isFinite(difficulty) && difficulty > 0;
  if (validDifficulty && speed > 0) {
    metric('interval', intervalLabel(difficulty * hashesPerDifficulty / speed), '1h avg · ' + rate(speed),
      'This average uses current network difficulty and six completed 10-minute intervals of pool hashrate. ' +
      'The next block could arrive much sooner or later.');
  } else {
    metric('interval', '—', !validDifficulty ? 'No network data' : speed === 0 ? 'No recent work' : 'Need 1h of history');
  }
  if (!blocks || c?.blocks_current === false || pool.missed_block_writes) {
    set('work-label', 'Recorded work');
    return metric('work', '—', 'No block history');
  }
  // Blocks arrive newest first. Pending and orphaned candidates do not reset work.
  const block = blocks.find(b => b.status === 'accepted');
  let older = null;
  if (block && block.at < day.start) {
    const monthStart = day.start + day.duration - estimateRanges['30d'][1];
    older = await poolChart(block.at < monthStart ? '1y' : '30d', signal);
    if (signal.aborted) return;
  }
  const {work, first, covered, end} = recordedWork(block, day, older);
  set('work-label', covered ? 'Work since block' : 'Recorded work');
  if (first === null || !Number.isFinite(work))
    return metric('work', '—', block && block.at >= end - day.span ? 'New round' : 'Awaiting history');
  const start = new Date(first * 1000);
  let note = 'From ' + chartDate.format(start) + ' ' + chartTime.format(start);
  if (covered && validDifficulty) {
    const pct = work / difficulty * 100;
    const text = pct > 0 && pct < 0.001 ? '<0.001' : pct >= 10000 ? diff(pct) : estimate.format(pct);
    note = text + '% of difficulty';
  }
  const source = block ? ' after solo block #' + fmt(block.height) : '';
  const until = new Date(end * 1000);
  metric('work', diff(work), note, 'Estimated credited difficulty' + source + ' from ' +
    start.toLocaleString() + ' to ' + until.toLocaleString() + '. ' +
    (covered ? 'We count full intervals after the win. Work can exceed 100% of current network difficulty.' :
      'Only saved, completed intervals are included. Some history may be missing.'));
}

function showNetwork(n) {
  set('height', n ? '#' + fmt(n.height) : '—');
  set('reward', n ? btc(n.reward) : '—');
  set('txs', fmt(n?.transactions));
  set('difficulty', n ? diff(n.difficulty) : '—');
  const amount =
    n?.difficulty_micro && n.difficulty_micro !== '0' ? workUnits(n.difficulty_micro) + ' · ' : '';
  el('difficulty').title = n?.target ? `${amount}nBits ${n.bits} · Target ${n.target}` : '';
  set('fee', pool.fee_bps / 100 + '%');
}
function showStats(data) {
  const [amount, unit] = Number.isFinite(data.hashrate) ? rate(data.hashrate).split(' ') : ['—', ''];
  el('rate').replaceChildren(amount + ' ', textTag('small', unit));
  set('rate-average', data.hashrate == null ? 'Awaiting regional data' : averageLabel(data.hashrate_window_seconds));
  const minute = el('rate-minute');
  minute.hidden = !Number.isFinite(data.hashrate_60s);
  minute.textContent = minute.hidden ? '' : 'Last 60s  ' + rate(data.hashrate_60s);
  minute.title = 'Credited work over the last 60 complete seconds, including idle time';
  // Older servers expose only connections. Never present these as workers
  // with accepted work, even when that is the only available count.
  const measured = Number.isSafeInteger(data.active_workers) && data.active_workers >= 0 &&
    data.active_workers <= data.connected && data.active_worker_window_seconds === 300;
  set('workers', measured ? fmt(data.active_workers) : '—');
  set(
    'stats-scope',
    (measured
      ? 'Active workers are connected and earned share credit in the last 5 minutes. '
      : 'The active worker count is unavailable. ') +
      (address ? 'Accepted shares cover connected workers.' : data.coverage
        ? 'Accepted shares cover the current runs of reporting regions.' : 'Accepted shares cover this server run.') +
      ' Best difficulty includes saved history.',
  );
  set('best', data.best == null && historyData?.best == null ? '—' : diff(Math.max(data.best || 0, historyData?.best || 0)));
  const value = typeof data.accepted === 'string' && /^[0-9]+$/.test(data.accepted)
    ? BigInt(data.accepted) : data.accepted;
  const label = fmt(value);
  if (label.length <= 9) {
    set('accepted', label);
    return;
  }
  // Preserve focus and expose the unabridged count on touchscreens.
  const field = el('accepted');
  let button = field.querySelector('button');
  if (!button) {
    button = textTag('button', '', 'exact');
    button.onclick = () => feedback(button.title);
    field.replaceChildren(button);
  }
  button.textContent = compact.format(value);
  button.title = label + ' accepted shares';
  button.setAttribute('aria-label', button.title);
}
function notice(msg) {
  set('notice', msg);
  el('notice').hidden = !msg;
}
async function refresh(force = false) {
  if (controller && !force) return;
  void refreshScores(force);
  controller?.abort();
  const current = (controller = new AbortController());
  const signal = current.signal;
  const timer = setTimeout(() => current.abort(), 12000);
  try {
    const [p, n] = await Promise.all([get('pool', signal), get('network', signal)]);
    pool = p;
    updateRegions(p);
    displayConnection();
    el('testnet-note').hidden = p.network !== 'regtest' || view === operator?.route;
    set('network', p.network);
    const partial = p.coverage && (p.coverage.reporting < p.coverage.total ||
      p.coverage.tip_disagreement || (p.online && p.regions.some(r => !r.online)));
    set('status', partial ? (p.coverage.reporting ? 'Partial' : 'No reports') : p.online ? 'Online' : 'Syncing');
    el('status').classList.toggle('up', p.online && !partial);
    set('build', 'Public Pool ' + p.version + ' · ' + p.profile);
    notice(
      p.dispatch_errors
        ? 'A block could not be queued for Bitcoin Core. Check the server logs immediately.'
        : p.missed_block_writes
          ? 'Some block recovery data could not be saved. Check block status in Bitcoin Core and local storage.'
          : !p.online
            ? (p.coverage ? 'Waiting for a region with current work.' : 'Waiting for Bitcoin Core to synchronize.')
            : p.missed_shares
              ? fmt(p.missed_shares) +
                ' accepted shares could not be saved. Check local storage and system load.'
              : p.coverage
                ? ''
              : !p.local_ok
                ? 'Local storage is unavailable. Mining continues, but new records are at risk.'
                : !p.storage_ok
                  ? 'TimescaleDB is unavailable. The local journal is holding ' +
                    fmt(p.journal_shares) +
                    ' shares.'
                  : p.missed_events
                    ? 'Some statistics could not be recorded. Check system load.'
                    : '',
    );
    if (view === operator?.route) operator.render(await get(operator.route, signal), n);
    let blocks;
    if (!el('block-panel').hidden) {
      try {
        const before = blockCursors[blockCursors.length - 1];
        blocks = await get('blocks' + (before ? '?before=' + before : ''), signal);
        showBlocks(blocks);
      } catch (error) {
        if (signal.aborted) throw error;
        renderedBlocks = '';
        rows('block-rows', [], 6, 'Block history is unavailable.');
        if (p.storage_ok) notice('Block history is unavailable. Showing live statistics.');
      }
    }
    if (!el('dashboard').hidden) {
      const key = address ? 'miners/' + encodeURIComponent(address) : '';
      if (key && p.coverage && !p.regions.some(r =>
        r.reporting && (selectedSite === 'all' || r.site_id === selectedSite))) {
        // Do not send a private lookup elsewhere or retain an old live count.
        minerRegions = [];
        showStats({ best: historyData?.best, coverage: p.coverage });
        showNetwork(n);
        rows('worker-rows', [], 7, 'No current worker report for this selection.');
        el('live-pages').hidden = true;
        notice('Waiting for the selected region to report. You can change the search above.');
        set('updated', 'Waiting for worker data');
        lastHistory = 0;
        draw();
        return;
      }
      const currentStats = address ? await get(key + '?offset=' + offset, signal) : p;
      if (signal.aborted) return;
      if (address) {
        minerRegions = currentStats.regions || [];
        if (currentStats.coverage && currentStats.coverage.reporting < currentStats.coverage.total)
          notice('Some regions could not return worker data. Showing the available results.');
        showWorkers(currentStats);
      }
      showNetwork(n);
      showStats(currentStats);
      if (force || now() - lastHistory >= 30) {
        const [series, workers] = await Promise.allSettled([
          get((key ? key + '/' : '') + 'hashrate?range=' + range, signal),
          key ? get(key + '/history?range=' + range + '&offset=' + historyOffset, signal) : null,
        ]);
        if (signal.aborted) throw signal.reason;
        historyData = series.value;
        if (key) showHistory(workers.value);
        if (series.status === 'fulfilled' && workers.status === 'fulfilled') {
          lastHistory = now();
          if ([series.value, workers.value].some(v => v?.coverage && v.coverage.reporting < v.coverage.total))
            notice('Some regions could not return history. Showing the data available.');
        } else if (p.storage_ok) {
          notice('Historical data is unavailable. Showing live statistics.');
        }
        showStats(currentStats);
        draw();
      } else if (!key || p.coverage) {
        // Follow the live readout without polling historical storage more often.
        draw();
      }
      if (!key) {
        try { await poolEstimates(n, blocks, signal); }
        catch { if (!signal.aborted) clearEstimates('History unavailable'); }
        if (signal.aborted) return;
      }
    }
    set('updated', 'Updated ' + new Date().toLocaleTimeString());
  } catch (err) {
    if (current !== controller) return;
    if (err.message.startsWith('Check')) notice(err.message);
    else {
      if (view === 'overview' && !address) clearEstimates('Disconnected');
      notice('Unable to refresh. Retrying in a few seconds.');
      set('status', 'Disconnected');
      el('status').classList.remove('up');
    }
  } finally {
    clearTimeout(timer);
    if (current === controller) controller = null;
  }
}
function navigate() {
  el('region-status').hidden = el('region-picker').hidden = true;
  minerRegions = [];
  clearTimeout(feedbackTimer);
  el('feedback').hidden = true;
  const route = location.hash.slice(1);
  if (route === '/terms' || route === 'terms') {
    location.replace('/terms');
    return;
  }
  view = route === 'blocks' || route === operator?.route ? route : 'overview';
  address = route.startsWith('miner/') ? route.slice(6) : '';
  offset = 0;
  historyOffset = 0;
  oldestBlock = '';
  renderedBlocks = '';
  blockCursors.length = 0;
  historyData = null;
  inspection = null;
  lastHistory = 0;
  const home = view === 'overview' && !address;
  el('dashboard').classList.toggle('pool-view', home);
  el('stats-scope').classList.toggle('visually-hidden', home);
  clearEstimates('Awaiting history');
  el('score-panel').hidden = el('donate').hidden = !home;
  if (!home) {
    scoreRequest?.abort();
    scoreRequest = null;
  }
  el('hero').classList.toggle('compact', !home);
  el('intro').hidden = el('connection').hidden = !home;
  el('back').hidden = home;
  el('dashboard').hidden = view !== 'overview';
  if (operator) operator.panel.hidden = view !== operator.route;
  el('all').hidden = view === 'blocks';
  set('blocks-label', view === 'blocks' ? 'Block history' : 'Recent blocks');
  el('block-panel').hidden = view === operator?.route || !!address;
  el('worker-panel').hidden = el('history-panel').hidden = el('filter').hidden = !address;
  el('live-pages').hidden = el('history-pages').hidden = el('block-pages').hidden = true;
  if (address && !/^[A-Za-z0-9]{14,90}$/.test(address)) {
    location.hash = 'overview';
    return;
  }
  el('address').value = '';
  el('address').placeholder = address ? 'Look up another address' : 'Enter a Bitcoin address';
  set('selected', address);
  set('rate-label', address ? 'Address hashrate' : 'Solo hashrate');
  set('stats-scope', '');
  set('history-range', '· ' + range);
  set(
    'title',
    address
      ? 'My miners'
      : view === 'blocks'
        ? 'Found blocks'
        : view === operator?.route
          ? operator.title
          : 'Public Pool',
  );
  updateTitle();
  for (const link of document.querySelectorAll('nav a')) {
    if (link.hash === '#' + view) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  for (const id of ['rate', 'workers', 'best', 'accepted']) set(id, '—');
  el('worker-rows').replaceChildren();
  el('history-rows').replaceChildren();
  el('block-rows').replaceChildren();
  window.scrollTo(0, 0);
  draw();
  refresh(true);
}
el('lookup').onsubmit = (e) => {
  e.preventDefault();
  const name = el('address').value.trim();
  if (!/^[A-Za-z0-9]{14,90}$/.test(name)) {
    notice('Enter a Bitcoin payout address without a worker name.');
    return;
  }
  el('address').blur();
  if (pool?.coverage) selectedAddress = name;
  if (name === address) navigate();
  else location.hash = 'miner/' + name;
};
document.querySelectorAll('.segments button').forEach(
  (button) =>
    (button.onclick = () => {
      range = button.textContent;
      inspection = null;
      historyOffset = 0;
      historyData = null;
      el('history-pages').hidden = true;
      el('history-rows').replaceChildren();
      set('history-range', '· ' + range);
      draw();
      for (const option of button.parentNode.children)
        option.setAttribute('aria-pressed', String(option === button));
      refresh(true);
    }),
);
el('previous').onclick = () => {
  offset = Math.max(0, offset - 250);
  refresh(true);
};
el('next').onclick = () => {
  offset += 250;
  refresh(true);
};
el('history-prev').onclick = () => {
  historyOffset = Math.max(0, historyOffset - 50);
  refresh(true);
};
el('history-next').onclick = () => {
  historyOffset += 50;
  el('history-next').disabled = true;
  refresh(true);
};
el('newer').onclick = () => {
  blockCursors.pop();
  refresh(true);
};
el('older').onclick = () => {
  if (!oldestBlock) return;
  blockCursors.push(oldestBlock);
  oldestBlock = '';
  el('older').disabled = true;
  refresh(true);
};
function updateTitle() {
  const name = el('title').textContent;
  document.title = (name === 'Public Pool' ? 'Solo mining' : name) + ' · Public Pool';
}
function displayConnection() {
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
  const host = (binding) => (local && binding) || location.hostname;
  const tcp = pool.stratum_port
    ? 'stratum+tcp://' + (pool.stratum_endpoint || host(pool.stratum_host) + ':' + pool.stratum_port)
    : '';
  const tls = pool.tls_port
    ? 'stratum+ssl://' + (pool.tls_endpoint || host(pool.tls_host) + ':' + pool.tls_port)
    : '';
  if (el('tcp-url').textContent !== tcp) set('tcp-url', tcp);
  el('tcp-line').hidden = el('plain').hidden = !tcp;
  const backup = pool.coverage && view !== 'pplns' && pool.backup_endpoint
    ? 'stratum+tcp://' + pool.backup_endpoint : '';
  el('backup-line').hidden = el('backup-option').hidden = !backup;
  if (el('backup-url').textContent !== backup) set('backup-url', backup);
  if (el('backup-endpoint').value !== backup) el('backup-endpoint').value = backup;
  el('v1-password').hidden = !tcp && !tls;
  if (el('tls-url').textContent !== tls) set('tls-url', tls);
  el('tls-line').hidden = !tls;
  const sv2 = pool.sv2_port && pool.sv2_authority
    ? 'stratum2+tcp://' + (pool.sv2_endpoint || host(pool.sv2_host) + ':' + pool.sv2_port)
    : '';
  if (el('sv2-url').textContent !== sv2) set('sv2-url', sv2);
  el('sv2-line').hidden = el('sv2-key-line').hidden = el('sv2-options').hidden = !sv2;
  const authority = sv2 ? pool.sv2_authority : '';
  const full = sv2 ? sv2 + '/' + authority : '';
  if (el('sv2').textContent !== full) set('sv2', full);
  if (el('sv2-key').textContent !== authority) set('sv2-key', authority);
  if (el('authority').textContent !== authority) set('authority', authority);
  set('protocol-label', !tcp && !tls ? 'Stratum V2' : sv2 ? 'Stratum V1 and V2' : 'Stratum V1');
  el('connect').disabled = document.querySelector('[data-copy="tcp-url"]').disabled = false;
  set('fee-label', pool.fee_bps ? pool.fee_bps / 100 + '% fee' : 'No fees');
}
el('connect').onclick = () => {
  if (!pool) return;
  el('endpoint').value = el('tcp-url').textContent;
  el('secure').hidden = !pool.tls_port;
  el('tls').value = el('tls-url').textContent;
  set(
    'connect-network',
    pool.network === 'regtest'
      ? 'Private regtest. Use a test address. These blocks have no monetary value.'
      : 'Use the pool address as seen from your miner.',
  );
  const loopback = (name) => name === 'localhost' || name === '[::1]' || name.startsWith('127.');
  const proto = pool.stratum_port ? 'stratum' : 'sv2';
  const localHost = pool[proto + '_host'];
  const setting = pool.stratum_port ? 'stratum.listen' : 'stratum.sv2_listen';
  el('bind-help').hidden =
    !!pool[proto + '_endpoint'] || !loopback(location.hostname) || (localHost && !loopback(localHost));
  set(
    'bind-help',
    localHost
      ? 'The TCP port is listening only on this computer. To connect a LAN miner, set ' + setting + ' to this computer’s LAN address and port, then restart the pool.'
      : 'For a separate miner, replace the loopback host in the URL with this computer’s LAN address.',
  );
  el('username').value = (address || 'YOUR_BITCOIN_ADDRESS') + '.worker1';
  set(
    'username-help',
    pool.network === 'regtest'
      ? address
        ? 'You can use this regtest address.'
        : 'Enter a valid regtest address.'
      : 'Replace the address with your own payout address on ' + pool.network + '.',
  );
  set(
    'payout',
    pool.fee_bps
      ? 'An operator fee of ' + pool.fee_bps / 100 + '% is paid to ' + pool.fee_address + '.'
      : 'Your payout address receives the full block reward, including transaction fees.',
  );
  el('setup').showModal();
};
let feedbackTimer;
function feedback(message) {
  clearTimeout(feedbackTimer);
  set('feedback', message);
  el('feedback').hidden = false;
  feedbackTimer = setTimeout(() => {
    el('feedback').hidden = true;
  }, 2000);
}
document.querySelectorAll('[data-copy]').forEach(
  (button) =>
    (button.onclick = async () => {
      const field = el(button.dataset.copy);
      const input = field instanceof HTMLInputElement;
      let copied = false;
      try {
        await navigator.clipboard.writeText(input ? field.value : field.textContent);
        copied = true;
      } catch {
        if (input) field.select();
        else window.getSelection().selectAllChildren(field);
      }
      if (input || button.closest('.copy')) {
        button.textContent = copied ? 'Copied' : 'Selected';
        setTimeout(() => (button.textContent = 'Copy'), 1600);
      } else {
        feedback(
          copied ? button.title.slice(5) + ' copied' : 'Text selected. Use your device’s Copy command.',
        );
        if (copied) {
          const icon = button.querySelector('use');
          button.classList.add('copied');
          icon.setAttribute('href', '#i-check');
          setTimeout(() => {
            icon.setAttribute('href', '#i-copy');
            button.classList.remove('copied');
          }, 1600);
        }
      }
    }),
);
window.addEventListener('hashchange', navigate);
navigate();
setInterval(() => {
  if (!document.hidden) refresh();
}, 5000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refresh(true);
});
