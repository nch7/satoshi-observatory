'use strict';

const $ = (id) => document.getElementById(id);
const integer = new Intl.NumberFormat('en-US');
const btcFormat = new Intl.NumberFormat('en-US', { maximumFractionDigits: 8 });
const monthFormat = new Intl.DateTimeFormat('en-US', { month: 'short', year: 'numeric', timeZone: 'UTC' });
const dayFormat = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const clockFormat = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'UTC' });
const attributionNames = { genesis: 'Genesis block', historical: 'Historical link', pattern: 'Patoshi pattern' };
const statusNames = { unspendable: 'Unspendable', unknown: 'Unchecked', spent: 'Spent', unspent: 'Unspent' };
const networkNames = { starting: 'Connecting', syncing: 'Catching up', live: 'Monitor live', stale: 'Feed delayed' };
const ui = { overview: null, page: 1, limit: 10, records: [], chart: 'orbit', month: '', chartKey: '', request: 0, overviewPending: false };

function escapeText(value) {
  const chars = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value ?? '').replace(/[&<>"']/g, char => chars[char]);
}
function icon(name) { return '<svg aria-hidden="true"><use href="#i-' + name + '"/></svg>'; }
function btc(sats) { return sats == null ? '—' : btcFormat.format(sats / 100000000); }
function dateOf(seconds) { return seconds == null ? 'Date unavailable' : dayFormat.format(new Date(seconds * 1000)); }
function monthOf(iso) { return monthFormat.format(new Date(iso + '-01T00:00:00Z')); }
function shortHash(value) { return value.length <= 19 ? value : value.slice(0, 10) + '…' + value.slice(-7); }
function typeTag(type) { return '<span class="type-tag ' + escapeText(type) + '">' + escapeText(attributionNames[type] || type) + '</span>'; }
function statusTag(status) { return '<span class="status-pill ' + escapeText(status) + '"><i></i>' + escapeText(statusNames[status] || status) + '</span>'; }

async function readAPI(path, timeout = 15000) {
  const response = await fetch('./api/' + path, { headers: { Accept: 'application/json' }, signal: AbortSignal.timeout(timeout) });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

function refreshOverview(data) {
  const { network, totals, months, activity, sources } = data;
  $('metric-outputs').textContent = integer.format(totals.outputs);
  $('metric-outputs-note').textContent = integer.format(totals.pattern) + ' labeled by pattern';
  $('metric-issued').textContent = btc(totals.issuedSats);
  $('metric-unspent').textContent = btc(totals.unspentSats);
  $('metric-unspent-note').textContent = totals.unknown
    ? integer.format(totals.unknown) + ' outputs still unchecked'
    : 'Across ' + integer.format(totals.unspent) + ' unspent outputs';
  $('metric-tip').textContent = network.tipHeight == null ? '—' : integer.format(network.tipHeight);
  $('metric-tip-note').textContent = network.indexedHeight == null ? 'Index starting' : 'Indexed to block ' + integer.format(network.indexedHeight);
  $('network-state').className = 'sync-state ' + network.state;
  $('network-state').innerHTML = '<i></i>' + escapeText(networkNames[network.state] || 'Checking');
  $('checked-at').textContent = network.checkedAt ? 'Checked ' + clockFormat.format(network.checkedAt * 1000) + ' UTC' : 'Awaiting chain check';
  $('method-coverage').textContent = integer.format(totals.unknown) + ' outputs await spend verification. The dashboard checks for new confirmed blocks every 30 seconds.';
  $('registry-count').textContent = integer.format(totals.outputs);
  $('registry-count').hidden = false;
  $('source-list').replaceChildren();
  for (const source of sources) {
    let url;
    try { url = new URL(source.url); } catch { continue; }
    if (url.protocol !== 'https:') continue;
    const item = document.createElement('li'), link = document.createElement('a');
    Object.assign(link, { href: url.href, textContent: source.name, target: '_blank', rel: 'noopener noreferrer' });
    item.appendChild(link);
    $('source-list').appendChild(item);
  }
  $('activity-list').innerHTML = activity.length ? activity.slice(0, 3).map(row =>
    '<a class="activity-item" href="https://mempool.space/tx/' + encodeURIComponent(row.spendTxid) + '" target="_blank" rel="noopener noreferrer" title="Open spending transaction in mempool.space"><span class="activity-glyph">' + icon('send') + '</span><span><strong>Block ' + integer.format(row.height) + ' reward</strong><small>' + escapeText(dateOf(row.spendTime)) + '</small></span><span class="activity-value">' + btc(row.valueSats) + ' BTC</span></a>'
  ).join('') : '<p class="empty-message">No confirmed spends in the checked outputs.</p>';
  const chartKey = JSON.stringify(months);
  if (chartKey !== ui.chartKey) {
    ui.chartKey = chartKey;
    $('month-select').innerHTML = '<option value="">All months</option>' + months.map(row => '<option value="' + escapeText(row.month) + '">' + monthOf(row.month) + '</option>').join('');
    $('month-select').value = ui.month;
    drawChart();
  }
}
async function loadOverview() {
  if (ui.overviewPending) return;
  ui.overviewPending = true;
  try {
    ui.overview = await readAPI('overview');
    refreshOverview(ui.overview);
    $('overview-error').hidden = true;
  } catch {
    $('network-state').className = 'sync-state';
    $('network-state').innerHTML = '<i></i>Feed unavailable';
    $('overview-error').textContent = ui.overview ? 'Connection interrupted. Showing the last available reading. Retrying in 30 seconds.' : 'The dashboard could not reach the data service. Retrying in 30 seconds.';
    $('overview-error').hidden = false;
  } finally { ui.overviewPending = false; }
}

function orbitGraph(months) {
  const cx = 193, cy = 129, inner = 26, outer = 97;
  const pitch = (outer - inner) / Math.max(1, months.length);
  const maxDay = Math.max(1, ...months.flatMap(row => row.days));
  const angle = day => -Math.PI / 2 + day * 2 * Math.PI / 31;
  const xy = (r, a) => [cx + r * Math.cos(a), cy + r * Math.sin(a)].map(n => n.toFixed(2)).join(' ');
  let shapes = '<defs><radialGradient id="aura"><stop offset="0" stop-color="#ed9758" stop-opacity=".13"/><stop offset=".8" stop-color="#ed9758" stop-opacity=".035"/><stop offset="1" stop-color="#ed9758" stop-opacity="0"/></radialGradient></defs><circle cx="193" cy="129" r="122" fill="url(#aura)"/>';
  for (const radius of [22, 102, 106]) {
    shapes += '<circle cx="' + cx + '" cy="' + cy + '" r="' + radius + '" fill="none" stroke="#9c7453" opacity=".4" stroke-width=".65"' + (radius === 106 ? ' stroke-dasharray="1 5"' : '') + '/>';
  }
  for (let tick = 0; tick < 120; tick++) {
    const a = angle(tick * 31 / 120), major = tick % 10 === 0;
    shapes += '<path d="M' + xy(108, a) + ' L' + xy(major ? 114 : 110, a) + '" stroke="' + (major ? '#be8e65' : '#6c5946') + '" stroke-width=".7"/>';
  }
  for (let day = 0; day < 31; day++) {
    const a = angle(day);
    shapes += '<path d="M' + xy(inner - 2, a) + ' L' + xy(outer + 1, a) + '" stroke="#71533d" opacity=".32" stroke-width=".6"/>';
  }
  for (let j = 0; j < months.length; j++) {
    const row = months[j], radius = inner + (j + .5) * pitch;
    shapes += '<g data-month="' + escapeText(row.month) + '" opacity="' + (ui.month && ui.month !== row.month ? '.17' : '1') + '" style="cursor:pointer">';
    const [year, month] = row.month.split('-').map(Number);
    const dayCount = new Date(Date.UTC(year, month, 0)).getUTCDate();
    for (let d = 0; d < dayCount; d++) {
      const count = row.days[d] || 0, strength = Math.sqrt(count / maxDay);
      const color = count ? 'rgb(' + [Math.round(112 + 143 * strength), Math.round(66 + 122 * strength), Math.round(42 + 90 * strength)].join(',') + ')' : '#2d2922';
      const start = angle(d + .06), end = angle(d + .94);
      shapes += '<path d="M' + xy(radius, start) + ' A' + radius.toFixed(2) + ' ' + radius.toFixed(2) + ' 0 0 1 ' + xy(radius, end) + '" stroke="' + color + '" stroke-width="' + (pitch * .72).toFixed(2) + '" fill="none"><title>' + escapeText(row.month) + '-' + String(d + 1).padStart(2, '0') + ' · ' + count + ' outputs</title></path>';
    }
    shapes += '</g>';
  }
  return shapes + '<circle cx="193" cy="129" r="17" fill="#29251f" stroke="#946b49" stroke-width=".8"/><text x="193" y="138" text-anchor="middle" fill="#e9ad77" font-family="Arial,sans-serif" font-size="26" transform="rotate(10 193 129)">₿</text><g fill="#a79a87" font-size="8" letter-spacing=".7"><text x="193" y="10" text-anchor="middle">DAY 01</text><text x="193" y="251" text-anchor="middle">DAY 16</text></g>';
}

function barGraph(months) {
  const x = 33, base = 205, plotW = 333, h = 149, peak = Math.max(1, ...months.map(row => row.count));
  const step = plotW / months.length;
  let graph = '';
  for (let line = 0; line <= 3; line++) {
    const y = base - line * h / 3;
    graph += '<path d="M33 ' + y + ' H370" stroke="#4d4b40" stroke-width=".7" stroke-dasharray="2 4"/><text x="28" y="' + (y + 3) + '" text-anchor="end" font-size="8" fill="#a9a69a">' + Math.round(peak * line / 3) + '</text>';
  }
  months.forEach((row, i) => {
    const left = x + step * i + 1.5, height = h * row.count / peak;
    graph += '<rect x="' + left + '" y="' + (base - height) + '" width="' + Math.max(1, step - 3) + '" height="' + height + '" rx="1.6" fill="' + (ui.month && row.month !== ui.month ? '#544233' : '#e49d69') + '" data-month="' + escapeText(row.month) + '" style="cursor:pointer"><title>' + monthOf(row.month) + ' · ' + integer.format(row.count) + ' outputs</title></rect>';
  });
  return graph + '<g fill="#b0b0a1" font-size="10"><text x="33" y="224">' + monthOf(months[0].month) + '</text><text x="369" y="224" text-anchor="end">' + monthOf(months.at(-1).month) + '</text></g>';
}
function drawChart() {
  const months = ui.overview?.months || [], orbital = ui.chart === 'orbit';
  $('orbit-view').setAttribute('aria-pressed', String(orbital));
  $('bars-view').setAttribute('aria-pressed', String(!orbital));
  $('chart-type').textContent = orbital ? 'Orbital calendar' : 'Monthly distribution';
  $('chart-key').hidden = !orbital;
  if (!months.length) return;
  const selected = months.find(row => row.month === ui.month);
  const firstYear = months[0].month.slice(0, 4), lastYear = months.at(-1).month.slice(0, 4);
  $('chart-period').textContent = selected ? monthOf(selected.month) : firstYear === lastYear ? firstYear : firstYear + '–' + lastYear;
  const description = orbital ? 'Each ring is a month, earliest at the center. Brighter days have more tracked rewards.' : 'Bar height shows the number of tracked rewards mined each month.';
  $('chart-help').textContent = selected ? integer.format(selected.count) + ' outputs mined for ' + btc(selected.issuedSats) + ' BTC in original rewards.' : description;
  $('mining-chart').innerHTML = '<title id="chart-title">' + (orbital ? 'Orbital mining calendar' : 'Monthly mining activity') + '</title><desc id="chart-desc">' + description + '</desc>' + (orbital ? orbitGraph(months) : barGraph(months));
}
for (const [id, view] of [['orbit-view', 'orbit'], ['bars-view', 'bars']]) {
  $(id).addEventListener('click', () => { ui.chart = view; drawChart(); });
}
$('month-select').addEventListener('change', event => { ui.month = event.target.value; drawChart(); });
$('mining-chart').addEventListener('click', event => {
  const selected = event.target.closest('[data-month]');
  if (!selected) return;
  ui.month = ui.month === selected.dataset.month ? '' : selected.dataset.month;
  $('month-select').value = ui.month;
  drawChart();
});

async function loadOutputs() {
  const token = ++ui.request;
  const params = new URLSearchParams({ q: $('search').value.trim(), attribution: $('attribution').value, status: $('status').value, page: ui.page, limit: ui.limit });
  $('results').setAttribute('aria-busy', 'true');
  try {
    const data = await readAPI('outputs?' + params);
    if (ui.request !== token) return;
    ui.records = data.records;
    const begin = (data.page - 1) * data.limit;
    $('results').innerHTML = data.records.length ? data.records.map((row, idx) =>
      '<tr><td><button class="addr" data-record="' + idx + '" aria-label="Inspect output from block ' + Number(row.height) + '"><span class="key-stamp">' + icon('key') + '</span>' + escapeText(shortHash(row.address)) + '</button></td><td class="numeric">' + integer.format(row.height) + '</td><td>' + typeTag(row.attribution) + '</td><td class="amount numeric">' + btc(row.valueSats) + ' BTC</td><td>' + statusTag(row.status) + '</td><td class="cell-action"><button class="row-detail" data-record="' + idx + '" aria-label="Open details for block ' + Number(row.height) + '">' + icon('chevron') + '</button></td></tr>'
    ).join('') : '<tr><td colspan="6" class="table-message">No outputs match these filters. <button data-clear>Clear filters</button></td></tr>';
    $('page-info').textContent = data.total ? integer.format(begin + 1) + '–' + integer.format(begin + data.records.length) + ' of ' + integer.format(data.total) + (data.total === 1 ? ' output' : ' outputs') : '0 outputs';
    $('prev').disabled = data.page <= 1;
    $('next').disabled = begin + data.records.length >= data.total;
  } catch {
    if (ui.request !== token) return;
    $('results').innerHTML = '<tr><td colspan="6" class="table-message">Could not load the registry. <button data-retry>Retry</button></td></tr>';
    $('page-info').textContent = 'Registry unavailable';
    $('prev').disabled = $('next').disabled = true;
  } finally { if (ui.request === token) $('results').removeAttribute('aria-busy'); }
}
function showRecord(row) {
  const facts = [['Address (public-key encoding)', row.address], ['Original reward', btc(row.valueSats) + ' BTC'], ['Mined', dateOf(row.time) + ' UTC'], ['Coinbase outpoint', row.txid + ':' + row.vout], ['Public key', row.pubkey]];
  if (row.extraNonce != null) facts.push(['Coinbase extraNonce', integer.format(row.extraNonce)]);
  if (row.spendTxid) facts.push(['Spending transaction', row.spendTxid], ['Spent in block', row.spendHeight == null ? 'Unavailable' : integer.format(row.spendHeight)], ['Spend date', dateOf(row.spendTime)]);
  const reason = { genesis: 'The genesis block subsidy never entered the spendable set.', historical: 'This reward funded the transaction Hal Finney identified as Satoshi’s 10 BTC test payment.', pattern: 'This block appears in the published Patoshi mining candidate set. Attribution to Satoshi is uncertain.' };
  $('detail-content').innerHTML = '<h2 id="detail-title">Block ' + integer.format(row.height) + ' reward</h2><div class="detail-badges">' + typeTag(row.attribution) + statusTag(row.status) + '</div><p class="dialog-lead">' + escapeText(reason[row.attribution]) + '</p><dl class="detail-list">' + facts.map(([name, value]) => '<div><dt>' + escapeText(name) + '</dt><dd>' + escapeText(value) + '</dd></div>').join('') + '</dl><div class="detail-actions"><button class="button" id="copy-outpoint">' + icon('copy') + 'Copy outpoint</button><a href="https://mempool.space/tx/' + encodeURIComponent(row.txid) + '" target="_blank" rel="noopener noreferrer">Coinbase transaction</a>' + (row.blockHash ? '<a href="https://mempool.space/block/' + encodeURIComponent(row.blockHash) + '" target="_blank" rel="noopener noreferrer">Mining block</a>' : '') + (row.spendTxid ? '<a href="https://mempool.space/tx/' + encodeURIComponent(row.spendTxid) + '" target="_blank" rel="noopener noreferrer">Spending transaction</a>' : '') + '</div>';
  const balances = document.createElement('section');
  balances.className = 'key-balances';
  balances.innerHTML = '<h3>Current key balances</h3><p>These balances include later receipts. Anyone can send to the key, so a deposit alone cannot identify its sender or prove who controls the key today.</p><button class="button" type="button">Check key balances</button><div class="balance-result" aria-live="polite"></div>';
  $('detail-content').appendChild(balances);
  const balanceButton = balances.querySelector('button'), result = balances.querySelector('.balance-result');
  balanceButton.addEventListener('click', async () => {
    balanceButton.disabled = true;
    balanceButton.textContent = 'Checking balances…';
    result.replaceChildren();
    try {
      const data = await readAPI('key?height=' + encodeURIComponent(row.height), 50000);
      if (!balances.isConnected || !$('detail-dialog').open) return;
      result.innerHTML = '<dl class="key-amounts"><div><dt>Original P2PK script</dt><dd>' + btc(data.p2pkSats) + ' BTC</dd></div><div><dt>Matching legacy address</dt><dd>' + btc(data.p2pkhSats) + ' BTC</dd></div></dl><small>Confirmed · ' + escapeText(data.source) + ' · ' + escapeText(clockFormat.format(data.checkedAt * 1000)) + ' UTC</small><a href="https://mempool.space/address/' + encodeURIComponent(row.address) + '" target="_blank" rel="noopener noreferrer">View legacy address activity</a>';
      balanceButton.textContent = 'Refresh balances';
    } catch {
      if (!balances.isConnected || !$('detail-dialog').open) return;
      result.textContent = 'The balance provider is unavailable.';
      balanceButton.textContent = 'Retry balance check';
    } finally { balanceButton.disabled = false; }
  });
  $('copy-outpoint').addEventListener('click', async event => {
    const button = event.currentTarget;
    try { await navigator.clipboard.writeText(row.txid + ':' + row.vout); button.textContent = 'Copied'; }
    catch { button.textContent = 'Select the outpoint above to copy'; }
  });
  $('detail-dialog').showModal();
}
function clearFilters() {
  $('search').value = '';
  $('attribution').value = $('status').value = 'all';
  ui.page = 1;
}
$('results').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.hasAttribute('data-record')) showRecord(ui.records[Number(button.dataset.record)]);
  if (button.hasAttribute('data-clear')) { clearFilters(); loadOutputs(); }
  if (button.hasAttribute('data-retry')) loadOutputs();
});
let debounce;
$('search').maxLength = 200;
$('search').addEventListener('input', () => { clearTimeout(debounce); ui.page = 1; debounce = setTimeout(loadOutputs, 180); });
for (const id of ['attribution', 'status']) $(id).addEventListener('change', () => { ui.page = 1; loadOutputs(); });
$('prev').addEventListener('click', () => { ui.page = Math.max(1, ui.page - 1); loadOutputs(); });
$('next').addEventListener('click', () => { ui.page++; loadOutputs(); });
$('all-spends').addEventListener('click', () => {
  clearFilters(); $('status').value = 'spent'; loadOutputs();
  location.hash = 'registry'; $('registry').scrollIntoView({ block: 'start' });
});
for (const button of document.querySelectorAll('[data-method]')) button.addEventListener('click', () => $('method-dialog').showModal());
for (const button of document.querySelectorAll('[data-close]')) button.addEventListener('click', () => button.closest('dialog').close());
for (const dialog of document.querySelectorAll('dialog')) dialog.addEventListener('click', event => {
  if (event.target !== dialog) return;
  const box = dialog.getBoundingClientRect();
  if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
});
function updateNav() {
  const current = location.hash === '#registry' ? '#registry' : '#overview';
  for (const link of document.querySelectorAll('nav a')) {
    link.classList.toggle('active', link.hash === current);
    if (link.hash === current) link.setAttribute('aria-current', 'location'); else link.removeAttribute('aria-current');
  }
}
window.addEventListener('hashchange', updateNav);
function refresh() { if (!document.hidden) { loadOverview(); loadOutputs(); } }
updateNav();
loadOverview();
loadOutputs();
setInterval(refresh, 30000);
document.addEventListener('visibilitychange', refresh);
