'use strict';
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
const ms = (n) => (n / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 }) + ' ms';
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
function entries(id, items) {
  el(id).replaceChildren(
    ...items.map(([name, value]) => {
      const line = document.createElement('div');
      line.append(textTag('dt', name), textTag('dd', value));
      return line;
    }),
  );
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
  const peak = Math.max(...values, 0);
  const unit = magnitude(peak);
  // Round the scale up to a readable step, keeping even isolated peaks visible.
  const rawStep = (peak * 1.06) / 4;
  const multiple = 10 ** Math.floor(Math.log10(rawStep || 1));
  const top = Math.ceil((rawStep / multiple) * 2) * multiple * 2;
  const left = top ? 67 : 2,
    right = w - 5,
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
    ctx.fillStyle = '#a5b7cf';
    ctx.textAlign = t === 0 ? 'left' : t === ticks - 1 ? 'right' : 'center';
    ctx.fillText(stamp, x(i), h - 3, ((right - left) / (ticks - 1)) * 0.73);
  }
  el('empty').hidden = !!top;
  const emptyText = points.some((p) => p[2] > 0)
    ? 'Blocks accepted, but no shares met the assigned difficulty.'
    : 'No shares in this period';
  set('empty', historyData ? emptyText : 'Waiting for history');
  canvas.setAttribute(
    'aria-label',
    top ? 'Hashrate over ' + range + '. Peak ' + rate(peak) + '.' : 'No recorded hashrate over ' + range,
  );
  set('interval', historyData ? ago(span) + ' average' : 'No history');
  const accepted = points.reduce((sum, p) => sum + p[2], 0);
  set(
    'cursor',
    historyData
      ? fmt(accepted) + ' accepted in ' + range + (peak ? ' · Peak ' + rate(peak) : '')
      : 'Local time',
  );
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
  const i = inspection == null ? values.indexOf(peak) : Math.min(inspection, count - 1);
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
    const label = chartDate.format(date) + ' ' + chartTime.format(date) + ' · ' + rate(values[i]);
    set('cursor', label);
    canvas.setAttribute('aria-label', label);
  }
  ctx.beginPath();
  ctx.arc(x(i), y(values[i]), 3.5, 0, 2 * Math.PI);
  ctx.fillStyle = '#ffbf52';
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
        textTag('bdi', score.device || 'Unknown'),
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
        worker,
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
      const label = textTag('span', w.worker);
      const protocol = w.protocol === 'sv2-extended' ? 'SV2 Extended'
        : w.protocol === 'sv2-standard' ? 'SV2 Standard' : w.tls ? 'V1 TLS' : 'V1 TCP';
      label.title = w.agent + ' · ' + protocol + ' · ' + w.session;
      return [
        label,
        rate(w.hashrate),
        difficultyCell(w.difficulty_micro, diff(w.difficulty)),
        diff(w.best),
        fmt(w.accepted),
        fmt(w.rejected),
        w.last_share ? ago(now() - w.last_share) + ' ago' : '—',
        ago(now() - w.connected_at),
      ];
    }),
    8,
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
      return [w.worker, mean, fmt(w.accepted), difficultyCell(w.credited_micro), diff(w.best), start];
    }),
    6,
    data ? 'No work recorded for this address in the selected period.' : 'Worker history is unavailable.',
  );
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
  const [amount, unit] = rate(data.hashrate).split(' ');
  el('rate').replaceChildren(amount + ' ', textTag('small', unit));
  const period = data.hashrate_window_seconds;
  set('rate-average', Number.isInteger(period)
    ? Math.floor(period / 60) + 'm ' + String(period % 60).padStart(2, '0') + 's average'
    : '5–6 min average');
  const minute = el('rate-minute');
  minute.hidden = !Number.isFinite(data.hashrate_60s);
  minute.textContent = minute.hidden ? '' : 'Last 60s  ' + rate(data.hashrate_60s);
  minute.title = 'Credited work over the last 60 complete seconds, including idle time';
  set('workers', fmt(data.connected));
  set('best', diff(Math.max(data.best, historyData?.best || 0)));
  for (const key of ['accepted', 'rejected', 'stale']) {
    const label = fmt(data[key]);
    if (label.length <= 9) {
      set(key, label);
      continue;
    }
    // Preserve focus and expose the unabridged count on touchscreens.
    const field = el(key);
    let button = field.querySelector('button');
    if (!button) {
      button = textTag('button', '', 'exact');
      button.onclick = () => feedback(button.title);
      field.replaceChildren(button);
    }
    button.textContent = compact.format(data[key]);
    button.title = label + ' ' + key + ' shares';
    button.setAttribute('aria-label', button.title);
  }
}
function rejectionEntries(r) {
  return [
    ['Previous block tip', fmt(r.stale_tip)],
    ['Unknown job ID', fmt(r.unknown_job)],
    ['Expired job', fmt(r.expired_job)],
    ['Duplicate', fmt(r.duplicate)],
    ['Low difficulty', fmt(r.low_difficulty)],
    ['Invalid', fmt(r.invalid)],
  ];
}
function showDiagnostics(d, n) {
  const { rejections: r, sessions: s, refusals: f } = d;
  const v2 = d.sv2;
  el('sv2-details').hidden = el('sv2-reasons').hidden = !(v2 && d.sv2_capacity);
  if (v2 && d.sv2_capacity) {
    entries('sv2-stats', [
      ['Active sockets', fmt(v2.sockets)],
      ['Standard channels', fmt(v2.standard)],
      ['Extended channels', fmt(v2.extended)],
      ['Channel capacity', fmt(d.sv2_capacity)],
      ['Handshakes', fmt(v2.handshakes)],
      ['Channels opened', fmt(v2.opened)],
      ['Accepted shares', fmt(v2.accepted)],
      ['Rejected shares', fmt(v2.rejected)],
      ['Stale shares', fmt(v2.stale)],
      ['Setup errors', fmt(v2.setup_errors)],
      ['Protocol errors', fmt(v2.protocol_errors)],
      ['Channel errors', fmt(v2.channel_errors)],
      ['Timeouts', fmt(v2.timed_out)],
      ['Latest job writes', fmt(v2.last_sent)],
      ['Last write', v2.last_sent ? ms(v2.last_us) : '—'],
    ]);
    set('sv2-reason-note', v2.rejections
      ? 'Submissions from open V2 channels since startup'
      : 'This server version reports only V2 rejection totals.');
    entries('sv2-rejections', v2.rejections ? rejectionEntries(v2.rejections) : []);
    const invalid = v2.invalid_shares;
    el('sv2-invalid-details').hidden = !invalid;
    if (invalid) {
      entries('sv2-invalid', [
        ['Parameters or channel type', fmt(invalid.parameters)],
        ['Extranonce', fmt(invalid.extranonce)],
        ['Timestamp', fmt(invalid.ntime)],
        ['Version bits', fmt(invalid.version)],
        ['Duplicate cache full', fmt(invalid.history_limit)],
        ['Internal error', fmt(invalid.internal)],
      ]);
    }
  }
  entries('rejections', rejectionEntries(r));
  entries('sessions', [
    ['Active sockets', fmt(d.active) + ' / ' + fmt(d.capacity)],
    ['Sessions opened', fmt(s.opened)],
    ['Authorized', fmt(s.authorized)],
    ['Failed login attempts', fmt(s.failed_authorizations)],
    ['Closed before login', fmt(s.closed_before_auth)],
    ['Closed after login', fmt(s.closed_after_auth)],
    ['Peer closed or read failed', fmt(s.peer_or_read_error)],
    ['Protocol limit', fmt(s.protocol_limit)],
    ['Login timeout', fmt(s.auth_timeout)],
    ['Idle timeout', fmt(s.idle_timeout)],
    ['Write timeout', fmt(s.write_timeout)],
    ['Write failed', fmt(s.write_failure)],
    ...(d.return_available || s.returned || d.binary_total || d.binary_failures || d.returning ? [
      ...(d.return_available !== undefined ? [
        ['V1 return', d.return_available ? 'Available' : d.returning ? 'In progress' : 'Used'],
      ] : []),
      ['Binary streams active', fmt(d.binary_active)],
      ['Binary streams opened', fmt(d.binary_total)],
      ...(d.binary_pending !== undefined ? [
        ['Waiting for upstream', fmt(d.binary_pending)],
        ['Upstream retries', fmt(d.binary_retries)],
        ['Connected after retry', fmt(d.binary_recovered)],
      ] : []),
      ['Binary setup or timeout errors', fmt(d.binary_failures)],
      ['V1 sessions released', fmt(s.returned)],
    ] : []),
  ]);
  const { auth_failures: auth, login_timeouts: timeouts, first_shares: first, invalid_shares: invalid } = d;
  el('login-details').hidden = !(auth && timeouts);
  if (auth && timeouts) {
    entries('login-errors', [
      ['Before subscription', fmt(auth.unsubscribed)],
      ['Invalid parameters', fmt(auth.parameters)],
      ['Login format', fmt(auth.login)],
      ['Password format', fmt(auth.password)],
      ['Difficulty setting', fmt(auth.difficulty)],
      ['Worker name', fmt(auth.worker)],
      ['Address or network', fmt(auth.address)],
      ['No job available', fmt(auth.unavailable)],
    ]);
    entries('login-timeouts', [
      ['No application data', fmt(timeouts.silent)],
      ['Incomplete message', fmt(timeouts.partial)],
      ['Before subscription', fmt(timeouts.unsubscribed)],
      ['Subscribed only', fmt(timeouts.subscribed)],
      ['Login rejected', fmt(timeouts.rejected)],
    ]);
  }
  el('share-details').hidden = !(first && invalid);
  if (first && invalid) {
    entries('first-shares', [
      ['Waiting now', fmt(first.waiting)],
      ['Under 15 seconds', fmt(first.under_15s)],
      ['15 to 59 seconds', fmt(first.from_15s)],
      ['60 to 119 seconds', fmt(first.from_60s)],
      ['2 minutes or more', fmt(first.from_120s)],
      ['Closed without a share', fmt(first.closed_without_share)],
    ]);
    entries('invalid-shares', [
      ['Invalid parameters', fmt(invalid.parameters)],
      ['Login mismatch', fmt(invalid.login)],
      ['Job ID format', fmt(invalid.job_id)],
      ['Extranonce', fmt(invalid.extranonce)],
      ['Timestamp', fmt(invalid.ntime)],
      ['Nonce', fmt(invalid.nonce)],
      ['Version bits', fmt(invalid.version)],
      ['Duplicate cache full', fmt(invalid.history_limit)],
      ['Internal error', fmt(invalid.internal)],
    ]);
  }
  entries('admission', [
    ['Application', d.returning ? 'Returning V1 miners' : d.admitting ? 'Ready' : 'Hold'],
    ['Setup failed', fmt(s.setup_failure)],
    ['Refused at capacity', fmt(f.capacity)],
    ['Refused while offline', fmt(f.offline)],
    ['Event queue busy', fmt(f.event_pressure)],
    ['Worker queue full', fmt(f.worker_queue)],
  ]);
  entries('latency', [
    ['Job', fmt(d.generation)],
    ['Workers reporting', fmt(d.workers_reporting) + ' / ' + fmt(d.connections.length)],
    ['Completed writes', fmt(d.sent)],
    ['Template build', n ? ms(n.build_us) : '—'],
    ['First write', d.sent ? ms(d.first_us) : '—'],
    ['Median', d.sent ? ms(d.p50_us) : '—'],
    ['95th percentile', d.sent ? ms(d.p95_us) : '—'],
    ['99th percentile', d.sent ? ms(d.p99_us) : '—'],
    ['Last write', d.sent ? ms(d.last_us) : '—'],
  ]);
  entries('services', [
    ['Bitcoin Core', pool.online ? 'Online' : 'Unavailable'],
    [
      'Latest job source',
      n
        ? {
            tip: 'RPC tip check',
            periodic: 'RPC refresh',
            longpoll: 'RPC long poll',
            ipc: 'Mining IPC',
            zmq: 'ZMQ',
            submission: 'Submitted block',
            recovery: 'Recovered block',
            retry: 'RPC retry',
          }[n.source] || 'RPC'
        : '—',
    ],
    ...(pool.ipc_enabled
      ? [
          ['Mining IPC', pool.ipc_online ? 'Connected' : 'Reconnecting'],
          ['IPC notifications', fmt(pool.ipc_notifications)],
        ]
      : []),
    ['Template age', n ? ago(n.template_age) : '—'],
    ['Blocks awaiting submission', fmt(pool.queued_candidates)],
    ['Block dispatch errors', fmt(pool.dispatch_errors)],
    ['Unsaved block updates', fmt(pool.missed_block_writes)],
    ['Uptime', ago(pool.uptime)],
    ['Profile', pool.profile],
    ['Storage', pool.storage_ok ? 'Healthy' : 'Degraded'],
    ['Queued writes', fmt(pool.queued_writes)],
    ...(pool.profile === 'server'
      ? [
          ['Local journal', pool.local_ok ? 'Available' : 'Unavailable'],
          ['TimescaleDB', pool.postgres_ok ? 'Connected' : 'Disconnected'],
          ['Shares awaiting replay', fmt(pool.journal_shares)],
        ]
      : []),
    ['Unsaved shares', fmt(pool.missed_shares)],
    ['Dropped events', fmt(pool.missed_events)],
  ]);
  el('lanes').replaceChildren(
    ...d.connections.map((n, i) => textTag('span', '#' + (i + 1) + ' · ' + fmt(n) + ' connections')),
  );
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
    el('instance').hidden = !p.instance;
    set('instance', p.instance ? 'Instance · ' + p.instance : '');
    updateTitle();
    displayConnection();
    el('testnet-note').hidden = p.network !== 'regtest' || view === 'diagnostics';
    set('network', p.network);
    set('status', p.online ? 'Online' : 'Syncing');
    el('status').classList.toggle('up', p.online);
    set('build', 'Public Pool ' + p.version + ' · ' + p.profile);
    notice(
      p.dispatch_errors
        ? 'A block could not be queued for Bitcoin Core. Check the server logs immediately.'
        : p.missed_block_writes
          ? 'Some block recovery data could not be saved. Check block status in Bitcoin Core and local storage.'
          : !p.online
            ? 'Waiting for Bitcoin Core to synchronize.'
            : p.missed_shares
              ? fmt(p.missed_shares) +
                ' accepted shares could not be saved. Check local storage and system load.'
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
    if (view === 'diagnostics') showDiagnostics(await get('diagnostics', signal), n);
    if (!el('block-panel').hidden) {
      try {
        const before = blockCursors[blockCursors.length - 1];
        showBlocks(await get('blocks' + (before ? '?before=' + before : ''), signal));
      } catch (error) {
        if (signal.aborted) throw error;
        renderedBlocks = '';
        rows('block-rows', [], 6, 'Block history is unavailable.');
        if (p.storage_ok) notice('Block history is unavailable. Showing live statistics.');
      }
    }
    if (!el('dashboard').hidden) {
      const key = address ? 'miners/' + encodeURIComponent(address) : '';
      const currentStats = address ? await get(key + '?offset=' + offset, signal) : p;
      if (address) showWorkers(currentStats);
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
        } else if (p.storage_ok) {
          notice('Historical data is unavailable. Showing live statistics.');
        }
        draw();
        showStats(currentStats);
      }
    }
    set('updated', 'Updated ' + new Date().toLocaleTimeString());
  } catch (err) {
    if (current !== controller) return;
    if (err.message.startsWith('Check')) notice(err.message);
    else {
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
  clearTimeout(feedbackTimer);
  el('feedback').hidden = true;
  const route = location.hash.slice(1);
  if (route === '/terms' || route === 'terms') {
    location.replace('/terms');
    return;
  }
  view = ['blocks', 'diagnostics'].includes(route) ? route : 'overview';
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
  el('score-panel').hidden = el('donate').hidden = !home;
  if (!home) {
    scoreRequest?.abort();
    scoreRequest = null;
  }
  el('hero').classList.toggle('compact', !home);
  el('intro').hidden = el('connection').hidden = !home;
  el('back').hidden = home;
  el('dashboard').hidden = view !== 'overview';
  el('diagnostic-panel').hidden = view !== 'diagnostics';
  el('all').hidden = view === 'blocks';
  set('blocks-label', view === 'blocks' ? 'Block history' : 'Recent blocks');
  el('block-panel').hidden = view === 'diagnostics' || !!address;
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
  set(
    'stats-scope',
    (address ? 'Share counts cover live workers.' : 'Share counts cover this server run.') +
      ' Best difficulty includes saved history.',
  );
  set('history-range', '· ' + range);
  set(
    'title',
    address
      ? 'My miners'
      : view === 'blocks'
        ? 'Found blocks'
        : view === 'diagnostics'
          ? 'Diagnostics'
          : 'Public Pool',
  );
  updateTitle();
  for (const link of document.querySelectorAll('nav a')) {
    if (link.hash === '#' + view) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  for (const id of ['rate', 'workers', 'best', 'accepted', 'rejected', 'stale']) set(id, '—');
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
  const prefix = pool?.instance ? pool.instance + ' · ' : '';
  document.title = prefix + (name === 'Public Pool' ? 'Solo mining' : name) + ' · Public Pool';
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
