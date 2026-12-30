// Live zone board: cards, charts, alerts, recommendations, movement log and admin controls.
// Data comes from /api/zones and refreshes by itself. All text is inserted with textContent.
(function () {
  'use strict';
  var board = document.getElementById('zoneBoard');
  if (!board) return;
  var page = document.getElementById('zonePage');
  var isAdmin = !!page && page.dataset.admin === '1';
  var csrf = page ? page.dataset.csrf : '';
  var API = board.dataset.api, EVERY = (parseInt(board.dataset.interval, 10) || 10) * 1000;
  var NS = 'http://www.w3.org/2000/svg';
  var COLORS = { low: 'var(--leaf)', moderate: 'var(--saffron)', high: 'var(--kumkum)' };
  var PALETTE = ['var(--maroon-700)', 'var(--saffron)', 'var(--gold)', 'var(--leaf)', 'var(--ink-soft)'];
  var $ = function (id) { return document.getElementById(id); };
  var last = null, entryEndsAt = 0, capsSig = '', picked = false;

  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; }
  function sv(tag, attrs, text) {
    var n = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function fmtDuration(s) { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + (s % 60 < 10 ? '0' : '') + (s % 60); }

  // ------------------------------------------------------------ pieces
  function renderEntry(entry) {
    var box = $('zbEntry'); clear(box);
    box.className = 'zb-entry zb-' + entry.mode;
    box.appendChild(el('b', null, 'Entry: '));
    box.appendChild(document.createTextNode(entry.label));
    if (entry.mode === 'slow') box.appendChild(document.createTextNode(' (' + entry.slow_limit + ' people per ' + entry.slow_window_minutes + ' min)'));
    if (entry.mode === 'delay') {
      entryEndsAt = Date.now() + entry.remaining_seconds * 1000;
      box.appendChild(document.createTextNode(' (reopens in '));
      box.appendChild(el('span', null, fmtDuration(entry.remaining_seconds))).id = 'zbCountdown';
      box.appendChild(document.createTextNode(')'));
    }
    if (entry.note) box.appendChild(document.createTextNode(' · ' + entry.note));
  }
  setInterval(function () {
    var c = $('zbCountdown'); if (c && entryEndsAt) c.textContent = fmtDuration((entryEndsAt - Date.now()) / 1000);
  }, 1000);

  function renderAlerts(list) {
    var box = $('zbAlerts'); clear(box);
    list.forEach(function (a) {
      var d = el('div', 'zb-alert zb-alert-' + a.level);
      d.appendChild(el('strong', null, a.level === 'full' ? 'At capacity: ' : 'Approaching capacity: '));
      d.appendChild(document.createTextNode(a.message + ' (since ' + a.created_at.slice(11, 16) + ')'));
      box.appendChild(d);
    });
  }

  function renderCards(zones) {
    var box = $('zbCards'); clear(box);
    zones.forEach(function (z) {
      var c = el('article', 'card zone-card lv-' + z.level);
      var head = el('div', 'row between');
      head.appendChild(el('h3', null, z.name));
      var b = el('span', 'crowd crowd-' + z.level); b.appendChild(el('i')); b.appendChild(document.createTextNode(z.label));
      head.appendChild(b); c.appendChild(head);
      var cnt = el('p', 'zone-count'); cnt.appendChild(el('b', null, String(z.occupancy)));
      cnt.appendChild(document.createTextNode(' of ' + z.capacity + ' people')); c.appendChild(cnt);
      var tr = el('div', 'bar-track'); tr.setAttribute('aria-hidden', 'true');
      var f = el('span', 'bar-fill' + (z.level === 'moderate' ? ' crowd-moderate-f' : z.level === 'high' ? ' crowd-high-f' : ''));
      f.style.width = Math.min(100, Math.max(z.occupancy ? 3 : 0, z.percent)) + '%'; tr.appendChild(f); c.appendChild(tr);
      var status = z.status === 'full' ? 'At or over capacity' : z.status === 'approaching' ? 'Approaching capacity' : 'Within capacity';
      c.appendChild(el('p', 'small', Math.round(z.percent) + '% full · ' + status)).style.margin = '.5rem 0 0';
      box.appendChild(c);
    });
  }

  function renderBars(zones, th) {
    var box = $('zbBars'); clear(box);
    var rowH = 38, W = 520, x0 = 150, w = 250, H = zones.length * rowH + 22;
    var s = sv('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'Zone utilisation chart', width: '100%' });
    zones.forEach(function (z, i) {
      var y = i * rowH + 6;
      s.appendChild(sv('text', { x: 0, y: y + 17, 'font-size': 13, style: 'fill:var(--ink)' }, z.name));
      s.appendChild(sv('rect', { x: x0, y: y + 4, width: w, height: 16, rx: 5, style: 'fill:var(--cream-2)' }));
      s.appendChild(sv('rect', { x: x0, y: y + 4, width: Math.max(z.occupancy ? 3 : 0, Math.min(100, z.percent) * w / 100), height: 16, rx: 5, style: 'fill:' + COLORS[z.level] }));
      s.appendChild(sv('text', { x: x0 + w + 10, y: y + 17, 'font-size': 12, style: 'fill:var(--ink-soft)' }, z.occupancy + '/' + z.capacity + ' · ' + Math.round(z.percent) + '%'));
    });
    [th.moderate, th.high].forEach(function (t) {
      var x = x0 + t * w / 100;
      s.appendChild(sv('line', { x1: x, x2: x, y1: 2, y2: H - 18, 'stroke-dasharray': '3 3', style: 'stroke:var(--gold)', 'stroke-width': 1.2 }));
      s.appendChild(sv('text', { x: x, y: H - 4, 'font-size': 11, 'text-anchor': 'middle', style: 'fill:var(--ink-soft)' }, t + '%'));
    });
    box.appendChild(s);
  }

  function renderDonut(dist, total) {
    var box = $('zbDonut'); clear(box);
    var r = 62, C = 2 * Math.PI * r;
    var s = sv('svg', { viewBox: '0 0 200 200', role: 'img', 'aria-label': 'Share of devotees by zone', width: '200', height: '200' });
    s.style.display = 'block'; s.style.margin = '0 auto';
    s.appendChild(sv('circle', { cx: 100, cy: 100, r: r, fill: 'none', 'stroke-width': 28, style: 'stroke:var(--cream-2)' }));
    var off = 0;
    dist.forEach(function (d, i) {
      if (!d.visitors || !total) return;
      var len = C * d.visitors / total;
      s.appendChild(sv('circle', { cx: 100, cy: 100, r: r, fill: 'none', 'stroke-width': 28, transform: 'rotate(-90 100 100)',
        'stroke-dasharray': len + ' ' + (C - len), 'stroke-dashoffset': -off, style: 'stroke:' + PALETTE[i % PALETTE.length] }));
      off += len;
    });
    s.appendChild(sv('text', { x: 100, y: 102, 'text-anchor': 'middle', 'font-size': 30, style: 'fill:var(--maroon-800);font-family:var(--display);font-weight:700' }, String(total)));
    s.appendChild(sv('text', { x: 100, y: 122, 'text-anchor': 'middle', 'font-size': 11, style: 'fill:var(--ink-soft)' }, 'people inside'));
    box.appendChild(s);
    var ul = el('ul', 'zb-legend');
    dist.forEach(function (d, i) {
      var li = el('li'); var sw = el('i', 'zb-swatch'); sw.style.background = PALETTE[i % PALETTE.length]; li.appendChild(sw);
      li.appendChild(document.createTextNode(d.name + ': ' + d.visitors + (total ? ' (' + Math.round(d.share) + '%)' : '')));
      ul.appendChild(li);
    });
    box.appendChild(ul);
    if (!total) box.appendChild(el('p', 'small muted', 'No devotees are recorded inside right now.'));
  }

  function renderTrend(t) {
    var box = $('zbTrend'); clear(box);
    if (!t || t.values.length < 2) { box.appendChild(el('p', 'muted', 'Not enough scan history yet today to draw a trend.')); return; }
    var W = 520, H = 170, L = 34, B = 24, max = Math.max(5, Math.max.apply(null, t.values));
    var s = sv('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'People inside the temple over time', width: '100%' });
    var step = (W - L - 8) / (t.values.length - 1);
    var pts = t.values.map(function (v, i) { return [L + i * step, H - B - (v / max) * (H - B - 12)]; });
    s.appendChild(sv('line', { x1: L, x2: W - 8, y1: H - B, y2: H - B, style: 'stroke:var(--gold-pale)' }));
    s.appendChild(sv('polygon', { points: pts.map(function (p) { return p.join(','); }).concat([(W - 8) + ',' + (H - B), L + ',' + (H - B)]).join(' '), style: 'fill:var(--gold-pale);opacity:.55' }));
    s.appendChild(sv('polyline', { points: pts.map(function (p) { return p.join(','); }).join(' '), fill: 'none', 'stroke-width': 2.4, style: 'stroke:var(--maroon-700)' }));
    s.appendChild(sv('text', { x: 0, y: 14, 'font-size': 11, style: 'fill:var(--ink-soft)' }, String(max)));
    s.appendChild(sv('text', { x: 0, y: H - B, 'font-size': 11, style: 'fill:var(--ink-soft)' }, '0'));
    s.appendChild(sv('text', { x: L, y: H - 6, 'font-size': 11, style: 'fill:var(--ink-soft)' }, t.labels[0]));
    s.appendChild(sv('text', { x: W - 8, y: H - 6, 'font-size': 11, 'text-anchor': 'end', style: 'fill:var(--ink-soft)' }, t.labels[t.labels.length - 1]));
    box.appendChild(s);
  }

  function renderReco(list) {
    var box = $('zbReco'); clear(box); box.className = 'zb-reco';
    if (!list.length) { box.appendChild(el('p', null, 'No zone is crowded right now and entry is open. Nothing to redirect.')); return; }
    list.forEach(function (r) {
      var p = el('p'); p.appendChild(el('strong', null, r.zone_name + ': '));
      p.appendChild(document.createTextNode(page ? r.text : r.devotee_tip)); box.appendChild(p);
    });
  }

  function zoneLabel(k, zones) {
    if (!k) return 'Entered';
    if (k === 'departed') return 'Left temple';
    var z = zones.filter(function (x) { return x.key === k; })[0]; return z ? z.name : k;
  }
  function renderEvents(snap) {
    var tb = $('zbEvents'); if (!tb) return; clear(tb);
    var ev = snap.events || [];
    if (!ev.length) { var tr = el('tr'), td = el('td', 'muted', 'No scans recorded yet.'); td.colSpan = 5; tr.appendChild(td); tb.appendChild(tr); return; }
    ev.forEach(function (e) {
      var tr = el('tr');
      [e.created_at.slice(11, 16), '#' + e.booking_id, String(e.visitors),
       zoneLabel(e.from_zone, snap.zones) + ' to ' + zoneLabel(e.to_zone, snap.zones) + (e.note ? ' (' + e.note + ')' : ''), e.staff].forEach(function (t) { tr.appendChild(el('td', null, t)); });
      tb.appendChild(tr);
    });
  }

  // ------------------------------------------------------------ admin controls
  function renderControls(snap) {
    if (!isAdmin) return;
    if (!picked) selected = snap.entry.mode;          // follow the real state until the admin chooses something
    document.querySelectorAll('#zbControls [data-mode]').forEach(function (b) { b.classList.toggle('is-on', b.getAttribute('data-mode') === selected); });
    var sig = JSON.stringify(snap.zones.map(function (z) { return z.capacity; }));
    var caps = $('zbCaps');
    if (sig !== capsSig && !caps.contains(document.activeElement)) {
      capsSig = sig; clear(caps);
      snap.zones.forEach(function (z) {
        var row = el('div', 'field'); var lab = el('label', null, z.name); lab.setAttribute('for', 'cap_' + z.key); row.appendChild(lab);
        var wrap = el('div', 'row');
        var inp = el('input'); inp.type = 'number'; inp.min = 1; inp.max = 5000; inp.value = z.capacity; inp.id = 'cap_' + z.key; inp.style.width = '7rem';
        var btn = el('button', 'btn btn-ghost btn-sm', 'Save'); btn.type = 'button';
        btn.addEventListener('click', function () { control(page.dataset.capacityUrl, { zone: z.key, capacity: inp.value }); });
        wrap.appendChild(inp); wrap.appendChild(btn); row.appendChild(wrap); caps.appendChild(row);
      });
    }
  }
  var selected = 'open';
  if (isAdmin) {
    document.querySelectorAll('#zbControls [data-mode]').forEach(function (b) {
      b.addEventListener('click', function () {
        selected = b.getAttribute('data-mode'); picked = true;
        document.querySelectorAll('#zbControls [data-mode]').forEach(function (x) { x.classList.toggle('is-on', x === b); });
      });
    });
    $('ctlApply').addEventListener('click', function () {
      control(page.dataset.entryUrl, { mode: selected, minutes: $('ctlMinutes').value, slow_limit: $('ctlSlow').value, note: $('ctlNote').value });
    });
    $('ctlClearAll').addEventListener('click', function () {
      if (window.confirm('Mark everyone currently inside as departed? Use this at closing time or after missed exit scans.')) control(page.dataset.clearUrl, { zone: 'all' });
    });
  }
  function control(url, body) {
    var msg = $('ctlMsg'); msg.textContent = 'Saving...';
    fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(body) })
      .then(function (r) { return r.json(); })
      .then(function (j) { msg.textContent = j.message || (j.ok ? 'Saved.' : 'Could not save.'); msg.style.color = j.ok ? 'var(--leaf)' : 'var(--kumkum)'; if (j.snapshot) { if (body.mode && j.ok) picked = false; render(j.snapshot); } })
      .catch(function () { msg.textContent = 'Could not reach the server.'; msg.style.color = 'var(--kumkum)'; });
  }

  // ------------------------------------------------------------ main
  function render(snap) {
    last = snap;
    $('zbUpdated').textContent = 'Updated ' + snap.updated_text + ' · refreshes every ' + (EVERY / 1000) + ' seconds';
    $('zbUpdated').style.color = '';
    $('zbNotice').textContent = snap.disclaimer;
    renderEntry(snap.entry); renderAlerts(snap.alerts); renderCards(snap.zones);
    renderBars(snap.zones, snap.thresholds); renderDonut(snap.distribution, snap.total_inside);
    renderTrend(snap.trend); renderReco(snap.recommendations); renderEvents(snap); renderControls(snap);
  }
  function refresh() {
    return fetch(API, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) { if (!r.ok) throw new Error('http'); return r.json(); })
      .then(render).catch(function () {
        $('zbUpdated').textContent = (last ? 'Connection lost. Showing the update from ' + last.updated_text + '. ' : 'Could not load the live crowd. ') + 'Retrying...';
        $('zbUpdated').style.color = 'var(--kumkum)';
      });
  }
  refresh();
  setInterval(function () { if (!document.hidden) refresh(); }, EVERY);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
})();
