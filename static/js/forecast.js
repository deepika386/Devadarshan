// Forecast accuracy dashboard: statistics, tables and SVG charts. Data comes from /api/forecast/accuracy.
// All text is inserted with textContent.
(function () {
  'use strict';
  var page = document.getElementById('fcPage');
  if (!page) return;
  var NS = 'http://www.w3.org/2000/svg';
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; }
  function sv(tag, a, text) { var n = document.createElementNS(NS, tag); Object.keys(a || {}).forEach(function (k) { n.setAttribute(k, a[k]); }); if (text !== undefined) n.textContent = text; return n; }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function sgn(v) { return (v > 0 ? '+' : '') + v; }
  function pct(v) { return v === null || v === undefined ? 'n/a' : v + '%'; }
  function dshort(s) { var d = new Date(s + 'T00:00:00'); return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short' }); }

  function tag(source) { return el('span', 'src-tag src-' + source, source === 'simulated' ? 'Simulated' : 'Actual'); }

  function kpis(d) {
    var box = $('fcKpis'); clear(box);
    var s = d.summary;
    if (!s) { box.appendChild(el('p', 'notice', d.source === 'actual'
      ? 'No real comparisons yet. A day appears here once it has passed, has at least one check-in, and a forecast was logged for it earlier.'
      : 'No simulated demo records are loaded. An admin can load them below.')); $('fcKpiNote').textContent = ''; return; }
    [[s.days, 'days compared'], [s.mae, 'average error (visitors)'], [pct(s.accuracy), 'accuracy'], [sgn(s.bias), 'bias (+ = over-predicts)'],
     [pct(s.within_15), 'days within 15% error'], [pct(s.category_hit), 'crowd level correct'], [s.rmse, 'RMSE (visitors)'], [pct(s.mape), 'mean % error']].forEach(function (k) {
      var c = el('div', 'card stat'); c.appendChild(el('b', null, String(k[0]))); c.appendChild(el('span', null, k[1])); box.appendChild(c);
    });
    $('fcKpiNote').textContent = 'Percentage errors skip days with zero actual visitors. Forecast used: the one made about ' + d.lead + ' day(s) before each date.';
  }

  function table(id, rows, cols, simulated) {
    var tb = $(id); clear(tb);
    if (!rows.length) { var tr = el('tr'); var td = el('td', 'muted', 'No records.'); td.colSpan = cols.length; tr.appendChild(td); tb.appendChild(tr); return; }
    rows.slice().reverse().forEach(function (r) {
      var tr = el('tr', simulated ? 'sim-row' : '');
      cols.forEach(function (c) { var td = el('td'); var v = c(r); if (v && v.nodeType) td.appendChild(v); else td.textContent = v; tr.appendChild(td); });
      tb.appendChild(tr);
    });
  }

  function lineChart(box, rows, simulated) {
    clear(box);
    if (!rows.length) { box.appendChild(el('p', 'muted', 'Nothing to chart yet.')); return; }
    var W = 520, H = 230, L = 40, R = 10, T = 10, B = 28, n = rows.length;
    var max = Math.max.apply(null, rows.map(function (r) { return Math.max(r.actual, r.predicted, r.high); })) * 1.1 || 10;
    var x = function (i) { return L + (n === 1 ? (W - L - R) / 2 : i * (W - L - R) / (n - 1)); };
    var y = function (v) { return T + (H - T - B) * (1 - v / max); };
    var s = sv('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'Predicted and actual visitors per day' });
    for (var g = 0; g <= 4; g++) {
      var v = max * g / 4;
      s.appendChild(sv('line', { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: 'var(--cream-2)' }));
      s.appendChild(sv('text', { x: L - 5, y: y(v) + 4, 'text-anchor': 'end' }, String(Math.round(v))));
    }
    var band = rows.map(function (r, i) { return x(i) + ',' + y(r.high); }).concat(rows.slice().reverse().map(function (r, i) { return x(n - 1 - i) + ',' + y(r.low); }));
    s.appendChild(sv('polygon', { points: band.join(' '), fill: 'var(--saffron)', opacity: '.15' }));
    function path(key, color, dash) {
      s.appendChild(sv('polyline', { points: rows.map(function (r, i) { return x(i) + ',' + y(r[key]); }).join(' '), fill: 'none', stroke: color, 'stroke-width': 2.2, 'stroke-dasharray': dash || '' }));
    }
    path('actual', 'var(--maroon-700)'); path('predicted', 'var(--saffron)', '6 4');
    [0, Math.floor((n - 1) / 2), n - 1].forEach(function (i) { if (rows[i]) s.appendChild(sv('text', { x: x(i), y: H - 8, 'text-anchor': 'middle' }, dshort(rows[i].day))); });
    s.appendChild(sv('text', { x: W - R, y: T + 10, 'text-anchor': 'end' }, simulated ? 'SIMULATED records' : 'Actual records'));
    box.appendChild(s);
  }

  function barChart(box, items, unit, maxv) {
    clear(box);
    if (!items.length) { box.appendChild(el('p', 'muted', 'Nothing to chart yet.')); return; }
    var rowH = 30, W = 520, x0 = 150, H = items.length * rowH + 8, max = maxv || Math.max.apply(null, items.map(function (i) { return i.value; })) || 1;
    var s = sv('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'Bar chart' });
    items.forEach(function (it, i) {
      var yy = i * rowH + 4, w = Math.max(2, (W - x0 - 60) * it.value / max);
      s.appendChild(sv('text', { x: x0 - 8, y: yy + 16, 'text-anchor': 'end' }, it.label));
      s.appendChild(sv('rect', { x: x0, y: yy + 3, width: w, height: 16, rx: 3, fill: 'var(--maroon-700)' }));
      s.appendChild(sv('text', { x: x0 + w + 6, y: yy + 16 }, it.value + unit));
    });
    box.appendChild(s);
  }

  function render(d) {
    var sim = d.source === 'simulated';
    document.querySelectorAll('[data-tab]').forEach(function (a) { if (a.dataset.tab === d.source) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
    var b = $('fcBanner'); clear(b);
    var m = d.model;
    var note = el('p', sim ? 'sim-banner' : 'notice');
    note.appendChild(el('strong', null, sim ? 'SIMULATED records. ' : 'Actual records. '));
    note.appendChild(document.createTextNode(sim
      ? 'These days and forecasts are computer-generated for demonstration. They are not temple data, and the accuracy shown does not describe real temple behaviour.'
      : 'Actual = visitors with a ticket checked in at the Main Entrance on that day (' + d.recorded_days.actual + ' real day(s) recorded so far). Walk-in devotees are not counted. '));
    if (!sim) note.appendChild(document.createTextNode('Forecasts were made by a model trained on: ' + m.label.toLowerCase() + '.'));
    b.appendChild(note);
    if (d.counts.actual === 0 && !sim) b.appendChild(el('p', 'small muted', 'Real comparisons build up by themselves: every forecast is logged, and compared with the real entries once the day has passed.'));

    kpis(d);
    lineChart($('chDaily'), d.daily, sim);
    barChart($('chWeekly'), d.weekly.map(function (w) { return { label: dshort(w.period), value: w.accuracy === null ? 0 : w.accuracy }; }), '%', 100);

    var srcCol = function (r) { return tag(r.source); };
    table('tbDaily', d.daily.slice(-30), [function (r) { return dshort(r.day); }, srcCol, function (r) { return r.predicted + ' (' + r.low + '-' + r.high + ')'; },
      function (r) { return r.actual; }, function (r) { return r.exits === null || r.exits === undefined ? 'n/a' : r.exits; }, function (r) { return sgn(r.error); },
      function (r) { return pct(r.pct_error); }, function (r) { return r.category + ' / ' + r.actual_category; }], sim);
    var agg = [function (r) { return r.period; }, function (r) { return r.days; }, function (r) { return r.predicted; }, function (r) { return r.actual; },
      function (r) { return sgn(r.error); }, function (r) { return pct(r.pct_error); }, function (r) { return r.mae; }, function (r) { return pct(r.accuracy); }];
    table('tbWeekly', d.weekly, agg, sim);
    table('tbMonthly', d.monthly, agg, sim);

    barChart($('chFactors'), m.importance.map(function (i) { return { label: i.label, value: i.visitors }; }), ' visitors');
    var tf = $('tbFactors'); clear(tf);
    d.factors.forEach(function (f) { var tr = el('tr'); tr.appendChild(el('td', 'small', f.label)); var td = el('td', f.effect >= 0 ? 'pos' : 'neg', sgn(f.effect)); tr.appendChild(td); tf.appendChild(tr); });

    var mb = $('fcModel'); clear(mb);
    mb.appendChild(el('h3', null, 'About the model'));
    mb.appendChild(el('p', 'small', m.statement));
    var ho = m.holdout;
    mb.appendChild(el('p', 'small muted', ho ? 'Held-out check on ' + ho.test_days + ' ' + ho.kind + ' days: average error ' + ho.mae + ' visitors, against ' + ho.baseline_mae +
      ' for simply guessing the average day.' + (ho.kind === 'simulated' ? ' (Simulated days: this measures how well it learns the simulated pattern, not real temple behaviour.)' : '') : 'Not enough days for a held-out check yet.'));
    mb.appendChild(el('p', 'small muted', 'Real days recorded: ' + d.recorded_days.actual + '. The model retrains by itself as real days arrive, and uses only real days from ' + m.min_real_days + ' real days on. Simulated days loaded for demonstration: ' + d.recorded_days.simulated + '.'));
  }

  var q = '?source=' + encodeURIComponent(page.dataset.source) + '&lead=' + encodeURIComponent(page.dataset.lead);
  fetch(page.dataset.api + q, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(render).catch(function () {
    $('fcBanner').appendChild(el('p', 'notice', 'Could not load the accuracy data. Reload the page.'));
  });
})();
