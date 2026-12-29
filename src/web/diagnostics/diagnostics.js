'use strict';

// Only the internal dashboard loads this script, before app.js.
globalThis.poolOperator = {
  route: 'diagnostics',
  title: 'Diagnostics',
  panel: document.getElementById('diagnostic-panel'),
  render: showDiagnostics,
};

const ms = (n) => (n / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 }) + ' ms';
function entries(id, items) {
  el(id).replaceChildren(
    ...items.map(([name, value]) => {
      const line = document.createElement('div');
      line.append(textTag('dt', name), textTag('dd', value));
      return line;
    }),
  );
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
  const activity = d.worker_activity;
  el('activity-details').hidden = !activity;
  if (activity) {
    entries('worker-activity', [
      ['Connected workers', fmt(activity.connected)],
      ['Credited in last 5 minutes', fmt(activity.active)],
      ['Earlier credit only', fmt(activity.expired)],
      ['Submitted without credit', fmt(activity.uncredited)],
      ['No submissions', fmt(activity.no_submissions)],
    ]);
  }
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
