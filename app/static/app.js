const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

let token = sessionStorage.getItem('token') || '';
let routers = [];
let currentRouterId = null;

async function api(path, opts = {}) {
  const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  const resp = await fetch(path, { ...opts, headers });
  if (resp.status === 401) { showLogin(); throw new Error('unauthorized'); }
  if (resp.status === 204) return null;
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(body.detail || resp.statusText);
  return body;
}

function toast(msg, isError = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('error', isError);
  el.classList.remove('hidden');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add('hidden'), 3500);
}

function fmtUptime(s) {
  if (!s) return '—';
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return `${d ? d + 'd ' : ''}${h}h ${m}m`;
}
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
function fmtDays(days) {
  if (!days || days.length === 7) return 'Every day';
  return days.map(d => DAYS[d]).join(', ');
}

// ---- login ----
function showLogin() { $('#login-view').classList.remove('hidden'); $('#app-view').classList.add('hidden'); }
function showApp() { $('#login-view').classList.add('hidden'); $('#app-view').classList.remove('hidden'); }

$('#login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const { token: t } = await api('/api/login', { method: 'POST', body: JSON.stringify({ password: $('#login-password').value }) });
    token = t; sessionStorage.setItem('token', t);
    showApp(); refreshAll();
  } catch (err) { $('#login-error').textContent = 'Wrong password'; }
});

// ---- tabs ----
$$('.tabs button').forEach(btn => btn.addEventListener('click', () => {
  $$('.tabs button').forEach(b => b.classList.remove('active'));
  $$('.tab').forEach(t => t.classList.remove('active'));
  btn.classList.add('active');
  $(`#tab-${btn.dataset.tab}`).classList.add('active');
  loadTab(btn.dataset.tab);
}));

function loadTab(tab) {
  if (!currentRouterId && tab !== 'audit') return;
  if (tab === 'overview') loadOverview();
  else if (tab === 'bandwidth') loadBandwidth();
  else if (tab === 'wifi') loadWifi();
  else if (tab === 'parental') loadSchedules();
  else if (tab === 'firewall') loadFirewall();
  else if (tab === 'audit') loadAudit();
}

// ---- routers ----
async function refreshRouters() {
  routers = await api('/api/routers');
  const list = $('#router-list');
  list.innerHTML = '';
  for (const r of routers) {
    const btn = document.createElement('button');
    btn.className = 'router-item' + (r.id === currentRouterId ? ' active' : '');
    btn.textContent = r.name;
    btn.title = r.host;
    btn.onclick = () => { currentRouterId = r.id; refreshRouters(); loadActiveTab(); };
    list.appendChild(btn);
  }
  if (!currentRouterId && routers.length) { currentRouterId = routers[0].id; refreshRouters(); }
  else if (!routers.length) currentRouterId = null;
}

$('#add-router-btn').onclick = () => $('#router-dialog').showModal();
$('#router-cancel').onclick = () => $('#router-dialog').close();

$('#router-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const body = {
    name: fd.get('name'), host: fd.get('host'), username: fd.get('username') || 'root',
    password: fd.get('password') || '',
    use_https: fd.get('use_https') === 'on', use_ssh: fd.get('use_ssh') === 'on',
    rpc_port: fd.get('rpc_port') ? +fd.get('rpc_port') : null,
    ssh_port: fd.get('ssh_port') ? +fd.get('ssh_port') : null,
  };
  try {
    await api('/api/routers', { method: 'POST', body: JSON.stringify(body) });
    $('#router-dialog').close(); e.target.reset();
    toast('Router added');
    await refreshRouters();
    if (!currentRouterId && routers.length) currentRouterId = routers[0].id;
    loadActiveTab();
  } catch (err) { toast(err.message, true); }
});

// ---- overview ----
async function loadOverview() {
  if (!currentRouterId) return;
  const cards = $('#status-cards');
  cards.innerHTML = '<div class="card">Loading…</div>';
  try {
    const { result: s } = await api(`/api/routers/${currentRouterId}/status`);
    cards.innerHTML = `
      <div class="card"><span class="label">Model</span><span>${esc(s.model || '—')}</span></div>
      <div class="card"><span class="label">Hostname</span><span>${esc(s.hostname || '—')}</span></div>
      <div class="card"><span class="label">Firmware</span><span>${esc(s.firmware || '—')}</span></div>
      <div class="card"><span class="label">Uptime</span><span>${fmtUptime(s.uptime_s)}</span></div>
      <div class="card"><span class="label">Load</span><span>${(s.load || []).map(x => x.toFixed(2)).join(' / ') || '—'}</span></div>
      <div class="card"><span class="label">Memory free</span><span>${s.memory?.free != null ? (s.memory.free / 1048576).toFixed(0) + ' MB' : '—'}</span></div>`;
  } catch (err) { cards.innerHTML = `<div class="card error-card">Status unavailable: ${esc(err.message)}</div>`; }

  try {
    const { result } = await api(`/api/routers/${currentRouterId}/devices`);
    const tbody = $('#devices-table tbody');
    tbody.innerHTML = (result.devices || []).map(d => `
      <tr>
        <td>${esc(d.hostname || '(unnamed)')}</td>
        <td>${esc(d.ip || '—')}</td>
        <td class="mono">${esc(d.mac || '')}</td>
        <td>${d.wifi ? `📶 ${esc(d.wifi.radio || '')}` : '🔗 wired'}</td>
        <td>${d.wifi?.signal_dbm != null ? d.wifi.signal_dbm + ' dBm' : '—'}</td>
      </tr>`).join('') || '<tr><td colspan="5">No devices found</td></tr>';
  } catch (err) { $('#devices-table tbody').innerHTML = `<tr><td colspan="5">Unavailable: ${esc(err.message)}</td></tr>`; }
}

// ---- bandwidth ----
function fmtRate(bps) {
  if (bps == null) return '—';
  const kbit = bps * 8 / 1000;
  if (kbit < 1000) return kbit.toFixed(0) + ' kbit/s';
  if (kbit < 1000000) return (kbit / 1000).toFixed(1) + ' Mbit/s';
  return (kbit / 1000000).toFixed(2) + ' Gbit/s';
}
function fmtBytes(b) {
  if (b == null) return '—';
  if (b < 1048576) return (b / 1024).toFixed(0) + ' KB';
  if (b < 1073741824) return (b / 1048576).toFixed(1) + ' MB';
  return (b / 1073741824).toFixed(2) + ' GB';
}

async function loadBandwidth() {
  if (!currentRouterId) return;
  try {
    const { interfaces } = await api(`/api/routers/${currentRouterId}/bandwidth`);
    $('#bw-table tbody').innerHTML = Object.entries(interfaces || {}).map(([name, i]) => `
      <tr>
        <td class="mono">${esc(name)}${i.up ? '' : ' <span class="badge off">down</span>'}</td>
        <td>${fmtRate(i.rx_bps)}</td>
        <td>${fmtRate(i.tx_bps)}</td>
        <td>${fmtBytes(i.rx_bytes)}</td>
        <td>${fmtBytes(i.tx_bytes)}</td>
      </tr>`).join('') || '<tr><td colspan="5">No interface data</td></tr>';
  } catch (err) { $('#bw-table tbody').innerHTML = `<tr><td colspan="5">Unavailable: ${esc(err.message)}</td></tr>`; }

  try {
    const { result } = await api(`/api/routers/${currentRouterId}/devices`);
    const stations = (result.devices || []).filter(d => d.wifi && d.wifi.rx_rate_kbit != null);
    $('#rates-table tbody').innerHTML = stations.map(d => `
      <tr>
        <td>${esc(d.hostname || '(unnamed)')}</td>
        <td class="mono">${esc(d.mac)}</td>
        <td>${esc(d.wifi.radio)}</td>
        <td>${d.wifi.rx_rate_kbit ? (d.wifi.rx_rate_kbit / 1000).toFixed(0) + ' Mbit/s' : '—'}</td>
        <td>${d.wifi.tx_rate_kbit ? (d.wifi.tx_rate_kbit / 1000).toFixed(0) + ' Mbit/s' : '—'}</td>
        <td>${d.wifi.signal_dbm != null ? d.wifi.signal_dbm + ' dBm' : '—'}</td>
      </tr>`).join('') || '<tr><td colspan="6">No WiFi stations with rate data</td></tr>';
  } catch (err) { $('#rates-table tbody').innerHTML = `<tr><td colspan="6">Unavailable: ${esc(err.message)}</td></tr>`; }
}

// ---- wifi ----
async function loadWifi() {
  if (!currentRouterId) return;
  try {
    const { result } = await api(`/api/routers/${currentRouterId}/wifi`);
    const tbody = $('#wifi-table tbody');
    tbody.innerHTML = (result || []).map(w => `
      <tr>
        <td>${esc(w.ssid || '(hidden)')}</td>
        <td>${esc(w.device || '')}</td>
        <td>${esc(w.mode || '')}</td>
        <td>${esc(w.encryption || 'none')}</td>
        <td><span class="badge ${w.disabled ? 'off' : 'on'}">${w.disabled ? 'Off' : 'On'}</span></td>
        <td><button data-section="${esc(w.section)}" data-enable="${w.disabled ? '1' : '0'}" class="wifi-toggle small">${w.disabled ? 'Turn on' : 'Turn off'}</button></td>
      </tr>`).join('') || '<tr><td colspan="6">No WiFi interfaces found</td></tr>';
    $$('.wifi-toggle', tbody).forEach(btn => btn.onclick = () => toggleWifi(btn.dataset.section, btn.dataset.enable === '1'));
  } catch (err) { $('#wifi-table tbody').innerHTML = `<tr><td colspan="6">Unavailable: ${esc(err.message)}</td></tr>`; }
}

async function toggleWifi(section, enabled) {
  if (!confirm(`${enabled ? 'Enable' : 'Disable'} ${section}? You may disconnect yourself.`)) return;
  try {
    await api(`/api/routers/${currentRouterId}/wifi/toggle`, {
      method: 'POST', body: JSON.stringify({ section, enabled }),
    });
    toast(`WiFi ${enabled ? 'enabled' : 'disabled'}`);
    loadWifi();
  } catch (err) { toast(err.message, true); }
}

// ---- parental ----
function buildDayPicker() {
  const el = $('#day-picker');
  el.innerHTML = DAYS.map((d, i) => `<label class="day"><input type="checkbox" name="day" value="${i}" checked>${d}</label>`).join('');
}
buildDayPicker();

$('#schedule-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!currentRouterId) return toast('Select a router first', true);
  const fd = new FormData(e.target);
  const days = [...e.target.querySelectorAll('input[name=day]:checked')].map(i => +i.value);
  const body = {
    router_id: currentRouterId, name: fd.get('name'), target_type: fd.get('target_type'),
    target: fd.get('target').trim(), days: days.length ? days : [0, 1, 2, 3, 4, 5, 6],
    start_time: fd.get('start_time'), end_time: fd.get('end_time'), enabled: true,
  };
  try {
    await api('/api/schedules', { method: 'POST', body: JSON.stringify(body) });
    e.target.reset(); buildDayPicker();
    toast('Schedule added');
    loadSchedules();
  } catch (err) { toast(err.message, true); }
});

async function loadSchedules() {
  if (!currentRouterId) return;
  const all = await api('/api/schedules');
  const mine = all.filter(s => s.router_id === currentRouterId);
  const tbody = $('#schedules-table tbody');
  tbody.innerHTML = mine.map(s => `
    <tr>
      <td>${esc(s.name)}</td>
      <td class="mono">${esc(s.target)}</td>
      <td>${fmtDays(s.days)}</td>
      <td>${s.start_time} – ${s.end_time}</td>
      <td><span class="badge ${s.enabled ? 'on' : 'off'}">${s.enabled ? 'Active' : 'Paused'}</span></td>
      <td><span class="badge ${s.cron_pushed ? 'on' : 'off'}">${s.cron_pushed ? 'On router' : 'App only'}</span></td>
      <td>
        <button class="small sched-toggle" data-id="${s.id}" data-enable="${s.enabled ? '0' : '1'}">${s.enabled ? 'Pause' : 'Resume'}</button>
        <button class="small sched-push" data-id="${s.id}" data-pushed="${s.cron_pushed ? '1' : '0'}">${s.cron_pushed ? 'Remove from router' : 'Push to router'}</button>
        <button class="small danger sched-del" data-id="${s.id}">Delete</button>
      </td>
    </tr>`).join('') || '<tr><td colspan="7">No schedules</td></tr>';
  $$('.sched-toggle', tbody).forEach(b => b.onclick = async () => {
    await api(`/api/schedules/${b.dataset.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: b.dataset.enable === '1' }) });
    loadSchedules();
  });
  $$('.sched-push', tbody).forEach(b => b.onclick = async () => {
    const pushed = b.dataset.pushed === '1';
    const path = pushed ? 'unpush' : 'push';
    try {
      await api(`/api/schedules/${b.dataset.id}/${path}`, { method: 'POST', body: '{}' });
      toast(pushed ? 'Schedule removed from router' : 'Schedule installed on router (cron)');
      loadSchedules();
    } catch (err) { toast(err.message, true); }
  });
  $$('.sched-del', tbody).forEach(b => b.onclick = async () => {
    if (!confirm('Delete this schedule?')) return;
    await api(`/api/schedules/${b.dataset.id}`, { method: 'DELETE' });
    loadSchedules();
  });
}

// ---- firewall ----
$('#forward-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!currentRouterId) return toast('Select a router first', true);
  const fd = new FormData(e.target);
  const body = {
    name: fd.get('name'), proto: fd.get('proto'), src_zone: 'wan',
    src_port: fd.get('src_port'), dest_ip: fd.get('dest_ip'), dest_port: fd.get('dest_port'),
  };
  try {
    await api(`/api/routers/${currentRouterId}/firewall/forwards`, { method: 'POST', body: JSON.stringify(body) });
    e.target.reset(); toast('Port forward added'); loadFirewall();
  } catch (err) { toast(err.message, true); }
});

async function loadFirewall() {
  if (!currentRouterId) return;
  try {
    const { result } = await api(`/api/routers/${currentRouterId}/firewall`);
    const fbody = $('#forwards-table tbody');
    fbody.innerHTML = (result.port_forwards || []).map(f => `
      <tr>
        <td>${esc(f.name || f.section)}</td>
        <td>${esc(f.proto || '')}</td>
        <td class="mono">${esc(f.src_dport || f.src_dip || '')}</td>
        <td class="mono">${esc((f.dest_ip || '') + ':' + (f.dest_port || ''))}</td>
        <td><span class="badge ${f.enabled === '0' ? 'off' : 'on'}">${f.enabled === '0' ? 'Off' : 'On'}</span></td>
        <td><button class="small danger fw-del" data-config="firewall" data-section="${esc(f.section)}">Delete</button></td>
      </tr>`).join('') || '<tr><td colspan="6">No port forwards</td></tr>';

    const rbody = $('#rules-table tbody');
    rbody.innerHTML = (result.rules || []).map(r => `
      <tr>
        <td>${esc(r.name || r.section)}</td>
        <td class="mono">${esc(r.src || '')}</td>
        <td class="mono">${esc(r.dest || '')}</td>
        <td>${esc(r.proto || '')}</td>
        <td>${esc(r.target || '')}</td>
        <td><span class="badge ${r.enabled === '0' ? 'off' : 'on'}">${r.enabled === '0' ? 'Off' : 'On'}</span></td>
        <td><button class="small danger fw-del" data-config="firewall" data-section="${esc(r.section)}">Delete</button></td>
      </tr>`).join('') || '<tr><td colspan="7">No traffic rules</td></tr>';

    $$('.fw-del').forEach(b => b.onclick = async () => {
      if (!confirm(`Delete ${b.dataset.config}.${b.dataset.section}?`)) return;
      try {
        await api(`/api/routers/${currentRouterId}/firewall/${b.dataset.config}/${b.dataset.section}`, { method: 'DELETE' });
        toast('Deleted'); loadFirewall();
      } catch (err) { toast(err.message, true); }
    });
  } catch (err) {
    $('#forwards-table tbody').innerHTML = `<tr><td colspan="6">Unavailable: ${esc(err.message)}</td></tr>`;
    $('#rules-table tbody').innerHTML = '';
  }
}

// ---- advanced ----
$('#ssh-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!currentRouterId) return toast('Select a router first', true);
  const cmd = e.target.command.value.trim();
  try {
    const result = await api(`/api/routers/${currentRouterId}/ssh`, { method: 'POST', body: JSON.stringify({ command: cmd }) });
    const out = [result.stdout || '', result.stderr || ''].filter(Boolean).join('\n');
    $('#ssh-output').textContent = out || `(exit code ${result.exit_code}, no output)`;
  } catch (err) { $('#ssh-output').textContent = 'Error: ' + err.message; }
});

$('#reboot-btn').onclick = async () => {
  if (!currentRouterId) return toast('Select a router first', true);
  if (!confirm('Reboot the router? Network will drop for about a minute.')) return;
  try { await api(`/api/routers/${currentRouterId}/reboot`, { method: 'POST', body: '{}' }); toast('Reboot requested'); }
  catch (err) { toast(err.message, true); }
};

// ---- audit ----
async function loadAudit() {
  const rows = await api('/api/audit?limit=200');
  $('#audit-table tbody').innerHTML = rows.map(a => `
    <tr>
      <td>${new Date(a.ts * 1000).toLocaleString()}</td>
      <td>${esc(a.router_name || '')}</td>
      <td class="mono">${esc(a.action)}</td>
      <td>${esc(a.detail || '')}</td>
      <td><span class="badge ${a.result === 'ok' ? 'on' : 'off'}">${esc(a.result)}</span></td>
    </tr>`).join('') || '<tr><td colspan="5">Nothing logged yet</td></tr>';
}

// ---- helpers ----
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function loadActiveTab() {
  const active = $('.tabs button.active');
  if (active) loadTab(active.dataset.tab);
}

function refreshAll() { refreshRouters().then(loadActiveTab).catch(console.error); }

if (token) { showApp(); refreshAll(); } else { showLogin(); }
setInterval(() => { if (currentRouterId && $('#tab-overview').classList.contains('active')) loadOverview(); }, 15000);
setInterval(() => { if (currentRouterId && $('#tab-bandwidth').classList.contains('active')) loadBandwidth(); }, 5000);
