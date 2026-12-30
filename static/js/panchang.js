// Panchang UI: calendar, Panchang card, timings, crowd insight, full view, and the compact card
// shown on the forecast and booking pages. All data comes from /api/panchang (server-side API call
// with caching). Text is always inserted with textContent.
(function () {
  'use strict';
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  var DEVI = { 0: true, 2: true, 5: true };      // Sunday, Tuesday, Friday

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function iso(y, m, d) { return y + '-' + pad(m) + '-' + pad(d); }
  function parse(s) { var p = s.split('-'); return { y: +p[0], m: +p[1], d: +p[2] }; }
  function longDate(s) {
    var p = parse(s), dt = new Date(p.y, p.m - 1, p.d);
    return DAYS[dt.getDay()] + ', ' + p.d + ' ' + MONTHS[p.m - 1].slice(0, 3) + ' ' + p.y;
  }
  function addDays(s, n) { var p = parse(s), dt = new Date(p.y, p.m - 1, p.d + n); return iso(dt.getFullYear(), dt.getMonth() + 1, dt.getDate()); }

  var store = new Map();            // date -> successful payload
  function getDay(date, signal) {
    if (store.has(date)) return Promise.resolve(store.get(date));
    return fetch('/api/panchang?date=' + encodeURIComponent(date), { credentials: 'same-origin', signal: signal })
      .then(function (r) { return r.json().then(function (j) { j._status = r.status; return j; }); })
      .then(function (j) {
        if (j.ok) store.set(date, j);
        return j;
      });
  }
  function networkProblem() {
    return { ok: false, panchang: null, full: [], observances: [], festival: null, insight: null, crowd: null,
             error: { code: 'network', message: 'Could not reach the server. Check your connection and try again.' } };
  }

  // ---------------------------------------------------------------- shared renderers
  function factsList(p) {
    var dl = el('dl', 'pc-facts');
    function row(label, value, sub) {
      if (!value) return;
      dl.appendChild(el('dt', null, label));
      var dd = el('dd', null, value);
      if (sub) dd.appendChild(el('small', null, sub));
      dl.appendChild(dd);
    }
    var t = p.tithi, n = p.nakshatra, lm = p.lunar_month;
    row('Tithi', (t.paksha ? t.paksha + ' ' : '') + t.name, t.ends_text ? 'until ' + t.ends_text : null);
    row('Paksha', p.paksha ? p.paksha + ' paksha' : null);
    row('Nakshatra', n.name, n.ends_text ? 'until ' + n.ends_text : null);
    row('Yoga', p.yoga.name, p.yoga.ends_text ? 'until ' + p.yoga.ends_text : null);
    row('Karana', p.karana.name, p.karana.ends_text ? 'until ' + p.karana.ends_text : null);
    if (lm.amanta) row('Lunar month', lm.amanta + (lm.adhik ? ' (Adhika)' : ''), 'Amanta' + (lm.purnimanta ? ' (Purnimanta: ' + lm.purnimanta + ')' : ''));
    row('Sunrise', p.sunrise_text);
    row('Sunset', p.sunset_text);
    return dl;
  }

  function errorBlock(err, onRetry) {
    var box = el('div', 'pc-warn');
    box.appendChild(el('strong', null, 'Panchang is unavailable right now. '));
    box.appendChild(document.createTextNode(err && err.message ? err.message : 'Please try again shortly.'));
    if (err && err.detail) box.appendChild(el('div', 'small', 'Admin detail: ' + err.detail));
    if (onRetry) {
      var b = el('button', 'btn btn-ghost btn-sm', 'Try again');
      b.type = 'button'; b.style.marginTop = '.6rem'; b.style.display = 'block';
      b.addEventListener('click', onRetry);
      box.appendChild(b);
    }
    return box;
  }

  // ---------------------------------------------------------------- compact card (forecast + booking pages)
  function initMini(box) {
    var date = box.getAttribute('data-date'), body = box.querySelector('[data-pc="body"]');
    getDay(date).catch(networkProblem).then(function (d) {
      clear(body);
      if (d.festival) {
        var f = el('p', null); f.appendChild(el('strong', null, d.festival.name)); body.appendChild(f);
      }
      if (d.ok) {
        var p = d.panchang, dl = el('dl'), rahu = null;
        p.timings.forEach(function (t) { if (t.key === 'rahu') rahu = t; });
        [['Tithi', (p.tithi.paksha ? p.tithi.paksha + ' ' : '') + p.tithi.name],
         ['Nakshatra', p.nakshatra.name],
         ['Lunar month', p.lunar_month.amanta ? p.lunar_month.amanta + ' (Amanta)' : null],
         ['Rahu Kalam', rahu ? rahu.text : null]].forEach(function (r) {
          if (!r[1]) return; dl.appendChild(el('dt', null, r[0])); dl.appendChild(el('dd', null, r[1]));
        });
        body.appendChild(dl);
      } else {
        body.appendChild(el('p', 'muted small', (d.error && d.error.message) || 'Panchang is unavailable right now.'));
      }
      if (d.insight) {
        var p2 = el('p', 'small'); p2.appendChild(el('span', 'pc-level lv-' + d.insight.level, d.insight.label));
        p2.appendChild(document.createTextNode(' ' + d.insight.summary));
        body.appendChild(p2);
      }
    });
  }

  // ---------------------------------------------------------------- full page
  function initPage(app) {
    var minD = app.dataset.min, maxD = app.dataset.max, today = app.dataset.today;
    var sel = app.dataset.date, view = { y: parse(sel).y, m: parse(sel).m };
    var monthCache = {}, ctrl = null, seq = 0;
    var $ = function (id) { return document.getElementById(id); };
    var card = $('pcCard'), grid = $('pcGrid'), input = $('pcDate');

    // ---- calendar
    function loadMonth() {
      var key = view.y + '-' + pad(view.m);
      if (monthCache[key]) { drawCalendar(); return; }
      drawCalendar();           // draw immediately, add festival marks when they arrive
      fetch('/api/calendar?month=' + key, { credentials: 'same-origin' }).then(function (r) { return r.json(); })
        .then(function (j) { if (j.ok) { monthCache[key] = j; if (key === view.y + '-' + pad(view.m)) drawCalendar(); } })
        .catch(function () {});
    }
    function drawCalendar() {
      var key = view.y + '-' + pad(view.m), data = monthCache[key] || { days: {} };
      $('pcCalTitle').textContent = MONTHS[view.m - 1] + ' ' + view.y;
      clear(grid);
      var first = new Date(view.y, view.m - 1, 1).getDay(), count = new Date(view.y, view.m, 0).getDate();
      for (var i = 0; i < first; i++) grid.appendChild(el('span', 'pcal-empty'));
      for (var d = 1; d <= count; d++) {
        var s = iso(view.y, view.m, d), wd = new Date(view.y, view.m - 1, d).getDay();
        var b = el('button', 'pcal-cell', String(d)); b.type = 'button'; b.setAttribute('data-date', s);
        var fests = data.days[s], label = longDate(s);
        if (fests) { b.classList.add('is-festival'); label += ': ' + fests.map(function (f) { return f.name; }).join(', '); b.title = label; }
        if (DEVI[wd]) { b.classList.add('is-devi'); label += ' (Rahukala puja day)'; }
        if (s === today) b.classList.add('is-today');
        if (s === sel) { b.classList.add('is-selected'); b.setAttribute('aria-current', 'date'); }
        if (s < minD || s > maxD) b.disabled = true;
        b.setAttribute('aria-label', label);
        grid.appendChild(b);
      }
      var prevOk = iso(view.y, view.m, 1) > minD, nextOk = iso(view.y, view.m, count) < maxD;
      $('pcMonthPrev').disabled = !prevOk; $('pcMonthNext').disabled = !nextOk;
      var through = data.festival_data_through;
      $('pcCalNote').textContent = through ? 'Festival dates on file run to ' + longDate(through) + '.' : '';
    }
    grid.addEventListener('click', function (e) {
      var b = e.target.closest('.pcal-cell'); if (b && !b.disabled) select(b.getAttribute('data-date'));
    });
    function shiftMonth(n) { var dt = new Date(view.y, view.m - 1 + n, 1); view = { y: dt.getFullYear(), m: dt.getMonth() + 1 }; loadMonth(); }
    $('pcMonthPrev').addEventListener('click', function () { shiftMonth(-1); });
    $('pcMonthNext').addEventListener('click', function () { shiftMonth(1); });

    // ---- date selection (calendar, date box, previous/next/today all end up here)
    function select(date) {
      if (!date || date < minD || date > maxD) return;
      sel = date; input.value = date;
      var p = parse(date);
      if (p.y !== view.y || p.m !== view.m) view = { y: p.y, m: p.m };
      loadMonth();
      try { history.replaceState(null, '', '?date=' + date); } catch (e) { /* ignore */ }
      loadDay(date);
    }
    input.addEventListener('change', function () { select(input.value); });
    $('pcPrev').addEventListener('click', function () { select(addDays(sel, -1)); });
    $('pcNext').addEventListener('click', function () { select(addDays(sel, 1)); });
    $('pcToday').addEventListener('click', function () { select(today); });

    // ---- loading a day
    function loadDay(date) {
      if (ctrl) ctrl.abort();
      ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
      var mine = ++seq;
      var cached = store.has(date);
      if (!cached) {
        card.setAttribute('aria-busy', 'true'); clear(card);
        card.appendChild(el('p', 'pc-skel', 'Loading Panchang for ' + longDate(date) + '...'));
      }
      getDay(date, ctrl ? ctrl.signal : undefined).catch(function (e) {
        if (e && e.name === 'AbortError') return null;
        return networkProblem();
      }).then(function (d) {
        if (!d || mine !== seq) return;         // a newer selection replaced this one
        render(date, d);
      });
    }

    function render(date, d) {
      card.setAttribute('aria-busy', 'false');
      var retry = function () { loadDay(date); };
      // main card
      clear(card);
      card.appendChild(el('h2', 'pc-date-title', longDate(date)));
      if (d.festival) {
        var fb = el('p', 'pc-festival');
        fb.appendChild(el('strong', null, d.festival.name));
        fb.appendChild(document.createTextNode(': ' + d.festival.note));
        card.appendChild(fb);
      }
      if (d.observances && d.observances.length) {
        var chips = el('div', 'pc-chips');
        d.observances.forEach(function (o) { chips.appendChild(el('span', 'pc-chip', o.name)); });
        card.appendChild(chips);
      }
      if (d.ok) {
        card.appendChild(factsList(d.panchang));
        if (d.stale) card.appendChild(el('p', 'pc-warn', 'Showing a saved copy. The Panchang service could not be refreshed just now.'));
        if (d.source && d.source.kind === 'local') {
          var ln = el('p', 'pc-warn', 'Calculated on this server for Bengaluru from the Sun and Moon positions (Lahiri ayanamsa), not fetched from a Panchang API. Times can differ by a few minutes from printed Panchangs.');
          if (d.fallback && d.fallback.detail) ln.appendChild(el('span', 'small', ' Admin: the API was not used (' + d.fallback.detail + ').')).style.display = 'block';
          card.appendChild(ln);
        }
      } else {
        card.appendChild(errorBlock(d.error, retry));
        if (d.festival || d.insight) card.appendChild(el('p', 'small', 'Festival and crowd information below is still available.'));
      }

      // timings
      var tbox = $('pcTimings'); clear(tbox);
      if (d.ok && d.panchang.timings.length) {
        d.panchang.timings.forEach(function (t) {
          var c = el('div', 'card pc-timing ' + (t.kind === 'auspicious' ? 'good' : 'avoid'));
          c.appendChild(el('h3', null, t.name));
          c.appendChild(el('span', 'when', t.text));
          c.appendChild(el('p', 'small muted', t.note));
          if (t.temple_note) c.appendChild(el('p', 'small', t.temple_note));
          if (t.slots && t.slots.length) c.appendChild(el('p', 'small', 'Overlaps booking slots: ' + t.slots.join('; ') + '.'));
          else c.appendChild(el('p', 'small muted', 'Outside the bookable darshan slots.'));
          tbox.appendChild(c);
        });
      } else {
        var c2 = el('div', 'card'); c2.style.gridColumn = '1 / -1';
        c2.appendChild(el('p', 'muted', d.ok ? 'The service did not return timings for this date.' : 'Timings need the Panchang service, which is unavailable right now.'));
        tbox.appendChild(c2);
      }

      // insight
      var ib = $('pcInsight'); clear(ib);
      if (d.insight) {
        var top = el('div', 'row');
        top.appendChild(el('span', 'pc-level lv-' + d.insight.level, d.insight.label));
        if (d.crowd) {
          var est = el('span', 'small');
          est.appendChild(document.createTextNode('System estimate for this date: '));
          var cat = d.crowd.category.toLowerCase();
          var badge = el('span', 'crowd crowd-' + cat); badge.appendChild(el('i')); badge.appendChild(document.createTextNode(d.crowd.category));
          est.appendChild(badge); top.appendChild(est);
        }
        ib.appendChild(top);
        ib.appendChild(el('p', null, d.insight.summary)).style.marginTop = '.7rem';
        var ul = el('ul', 'pc-points');
        d.insight.points.forEach(function (t) { ul.appendChild(el('li', null, t)); });
        ib.appendChild(ul);
        if (d.crowd && d.crowd.calmer && d.crowd.calmer.length) {
          var calm = d.crowd.calmer.map(function (s) { return clock(s.start) + ' to ' + clock(s.end) + ' (' + s.category + ', ' + s.remaining + ' places left)'; });
          ib.appendChild(el('p', 'small', 'Calmer open slots according to the existing forecast: ' + calm.join('; ') + '.'));
        }
        ib.appendChild(el('p', 'small muted', d.insight.basis + ' The system estimate is based on ' + d.insight.system_estimate_basis + '.'));
        var acts = el('div', 'row'); acts.style.marginTop = '.8rem';
        if (d.booking_url) { var a = el('a', 'btn btn-saffron btn-sm', 'Book a slot on this date'); a.href = d.booking_url; acts.appendChild(a); }
        if (d.crowd && d.crowd.in_booking_window) { var f2 = el('a', 'btn btn-ghost btn-sm', 'Open crowd forecast'); f2.href = '/forecast?date=' + date; acts.appendChild(f2); }
        ib.appendChild(acts);
      }

      // full view
      renderFull(d);

      // source line
      var src = $('pcSource');
      var local = d.source && d.source.kind === 'local';
      src.textContent = local
        ? 'Panchang for ' + (d.place || 'Bengaluru, Karnataka') + ', calculated in IST on this server (Lahiri ayanamsa); it matches published Bengaluru Panchangs to within a few minutes. When a Panchang API key is configured, the API is used first.'
        : 'Panchang data: ' + (d.source ? d.source.name : 'Panchang API') + ' for ' + (d.place || 'Bengaluru, Karnataka') +
        ', calculated in IST. Results are cached after the first lookup' + (d.cached ? ' (this one came from the cache).' : '.');
      src.textContent +=
        ' Tithi, nakshatra, yoga and karana are those prevailing at sunrise. Festival dates are from public sources and may differ by a day: confirm with the temple.';
    }

    function renderFull(d) {
      var fb = $('pcFullBody'); clear(fb);
      if (!d.ok || !d.full.length) { fb.appendChild(el('p', 'muted', 'Full details need the Panchang service, which is unavailable right now.')); return; }
      var wrap = el('div', 'table-wrap'), table = el('table'), tb = el('tbody'), group = null;
      d.full.forEach(function (r) {
        if (r.group !== group) {
          group = r.group;
          var h = el('tr'), th = el('th', null, group); th.colSpan = 2; h.appendChild(th); tb.appendChild(h);
        }
        var tr = el('tr'); tr.appendChild(el('td', null, r.label)); var td = el('td', null, r.value); td.style.fontWeight = '600'; tr.appendChild(td); tb.appendChild(tr);
      });
      table.appendChild(tb); wrap.appendChild(table); fb.appendChild(wrap);
      fb.appendChild(el('p', 'small muted', 'The service reports when the tithi, nakshatra, yoga and karana prevailing at sunrise end. The element that follows is not listed.')).style.marginTop = '.8rem';
    }

    function clock(hhmm) { var p = hhmm.split(':'), h = +p[0]; return ((h % 12) || 12) + ':' + p[1] + ' ' + (h < 12 ? 'am' : 'pm'); }

    // go
    input.value = sel;
    loadMonth();
    loadDay(sel);
  }

  // ---------------------------------------------------------------- start
  var app = document.getElementById('panchangApp');
  if (app) initPage(app);
  document.querySelectorAll('[data-panchang-mini]').forEach(initMini);
})();
