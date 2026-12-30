// Staff verification: camera scanning (where supported) + manual entry.
// All decisions are made by the server: this file only sends the code and shows the answer.
(function () {
  var app = document.getElementById('verifyApp');
  if (!app) return;
  var csrf = app.dataset.csrf, LOOKUP = app.dataset.lookup, CHECKIN = app.dataset.checkin;
  var $ = function (id) { return document.getElementById(id); };
  var video = $('video'), frame = $('frame'), camMsg = $('camMsg'), camBtn = $('camBtn');
  var result = $('result'), checkInBtn = $('checkInBtn'), clearBtn = $('clearBtn');
  var current = null;           // token currently on screen
  var stream = null, scanning = false, busy = false, lastSeen = '', lastAt = 0;

  var TITLES = {
    VALID: 'Valid ticket', CHECKED_IN: 'Checked in', UNPAID: 'Unpaid', CANCELLED: 'Cancelled',
    ALREADY_USED: 'Already used', INVALID: 'Invalid code', WRONG_DATE: 'Valid, but not for today',
    MOVE_OK: 'Ready to record movement', MOVED: 'Movement recorded', NOT_ENTERED: 'Not checked in yet',
    DUPLICATE: 'Duplicate scan', WRONG_ORDER: 'Out of order', ALREADY_LEFT: 'Already left the temple',
    ZONE_FULL: 'Zone is full', NO_ANNAPRASADAM: 'Annaprasadam not selected', ANNAPRASADAM_PENDING: 'Annaprasadam not completed', ENTRY_PAUSED: 'Entry paused', ENTRY_DELAYED: 'Entry delayed', ENTRY_SLOWED: 'Entry slowed',
    RELEASED: 'Released (no-show)', OUTSIDE_COLLECTION_TIME: 'Outside prasadam collection time'
  };
  var cpSel = $('checkpoint');
  function checkpoint() { return cpSel ? cpSel.value : 'entrance'; }
  function cpName() { return cpSel && cpSel.selectedIndex >= 0 ? cpSel.options[cpSel.selectedIndex].text : 'Main Entrance'; }
  function updateLabel() {
    checkInBtn.textContent = checkpoint() === 'entrance' ? 'Check in visitors' : 'Record movement';
    var nm = $('cpName'); if (nm) nm.textContent = cpName();
  }
  if (cpSel) {
    try { var saved = localStorage.getItem('dd_checkpoint'); if (saved) cpSel.value = saved; if (!cpSel.value) cpSel.selectedIndex = 0; } catch (e) { /* ignore */ }
    cpSel.addEventListener('change', function () {
      try { localStorage.setItem('dd_checkpoint', cpSel.value); } catch (e) { /* ignore */ }
      updateLabel(); clearBtn.click();
    });
    updateLabel();
  }

  function post(url, token) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ token: token, checkpoint: checkpoint() })
    }).then(function (r) {
      return r.json().catch(function () { return { code: 'INVALID', message: 'Unexpected reply from the server.' }; });
    });
  }

  function line(parent, label, value) {
    var p = document.createElement('p');
    p.style.margin = '.15rem 0';
    var b = document.createElement('strong'); b.textContent = label + ': ';
    p.appendChild(b); p.appendChild(document.createTextNode(value));
    parent.appendChild(p);
  }

  function show(data) {
    var code = data.code || 'INVALID';
    result.className = 'result r-' + code;
    result.textContent = '';          // names come from users, so build with textContent only
    var h = document.createElement('h2'); h.textContent = TITLES[code] || code; result.appendChild(h);
    line(result, 'Checkpoint', cpName());
    var m = document.createElement('p'); m.textContent = data.message || ''; result.appendChild(m);
    var b = data.booking;
    if (b) {
      line(result, 'Devotee', b.name);
      line(result, 'Visitors', String(b.visitors));
      line(result, 'Slot', b.date + ', ' + b.slot);
      line(result, 'Demo payment', (b.payment || 'none') + (b.txn_ref ? ' (' + b.txn_ref + ')' : ''));
      line(result, 'Booking', '#' + b.id);
      line(result, 'Annaprasadam', b.annaprasadam ? 'Included' + (b.prasadam_collected_at ? ' (collected ' + b.prasadam_collected_at + ')' : '') : 'Not selected');
    }
    if (data.zone && data.zone.name) {
      line(result, 'Zone', data.zone.name + (data.zone.capacity ? ': ' + data.zone.occupancy + ' of ' + data.zone.capacity + ' people (' + Math.round(data.zone.percent) + '%)' : ''));
    }
    checkInBtn.hidden = !data.can_check_in;
    clearBtn.hidden = false;
    if (navigator.vibrate) navigator.vibrate(code === 'VALID' ? 60 : [80, 60, 80]);
  }

  function lookup(token) {
    if (busy) return;
    busy = true; current = token;
    post(LOOKUP, token).then(show).catch(function () {
      show({ code: 'INVALID', message: 'Could not reach the server. Check the connection and try again.' });
    }).then(function () { busy = false; });
  }

  checkInBtn.addEventListener('click', function () {
    if (!current || busy) return;
    busy = true; checkInBtn.disabled = true;
    post(CHECKIN, current).then(show).catch(function () {
      show({ code: 'INVALID', message: 'Could not reach the server. Check the connection and try again.' });
    }).then(function () { busy = false; checkInBtn.disabled = false; });
  });

  clearBtn.addEventListener('click', function () {
    current = null; lastSeen = '';
    result.className = 'result';
    result.innerHTML = '<h2>Waiting for a ticket</h2><p class="muted" style="margin:0">Results appear here: valid, cancelled, unpaid, already used or invalid.</p>';
    checkInBtn.hidden = true; clearBtn.hidden = true;
    $('tokenInput').value = '';
  });

  $('manualForm').addEventListener('submit', function (e) {
    e.preventDefault();
    var v = $('tokenInput').value.trim();
    if (v) lookup(v);
  });

  // ---- camera
  function loadJsQR() {
    return new Promise(function (resolve, reject) {
      if (window.jsQR) return resolve();
      var s = document.createElement('script');
      s.src = 'https://cdn.jsdelivr.net/npm/jsqr@1.4.0/dist/jsQR.js';
      s.onload = resolve; s.onerror = reject;
      document.head.appendChild(s);
    });
  }

  function makeDecoder() {
    if ('BarcodeDetector' in window) {
      var det = new BarcodeDetector({ formats: ['qr_code'] });
      return Promise.resolve(function (v) {
        return det.detect(v).then(function (r) { return r.length ? r[0].rawValue : null; });
      });
    }
    return loadJsQR().then(function () {
      var c = document.createElement('canvas'), ctx = c.getContext('2d', { willReadFrequently: true });
      return function (v) {
        c.width = v.videoWidth; c.height = v.videoHeight;
        ctx.drawImage(v, 0, 0, c.width, c.height);
        var img = ctx.getImageData(0, 0, c.width, c.height);
        var q = window.jsQR(img.data, img.width, img.height);
        return Promise.resolve(q ? q.data : null);
      };
    });
  }

  function stopCamera() {
    scanning = false;
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
    stream = null; video.hidden = true; frame.hidden = true; camMsg.hidden = false;
    camBtn.textContent = 'Start camera';
  }

  function startCamera() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      camMsg.textContent = 'This browser cannot open the camera here. Use manual entry below.';
      return;
    }
    camMsg.textContent = 'Starting camera...';
    makeDecoder().then(function (decode) {
      return navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false })
        .then(function (s) {
          stream = s; video.srcObject = s; video.hidden = false; frame.hidden = false; camMsg.hidden = true;
          camBtn.textContent = 'Stop camera';
          return video.play();
        }).then(function () {
          scanning = true;
          (function loop() {
            if (!scanning) return;
            if (!busy && video.readyState >= 2) {
              decode(video).then(function (raw) {
                var now = Date.now();
                if (raw && (raw !== lastSeen || now - lastAt > 4000)) { lastSeen = raw; lastAt = now; lookup(raw); }
              }).catch(function () {});
            }
            setTimeout(loop, 250);
          })();
        });
    }).catch(function (err) {
      stopCamera();
      camMsg.hidden = false;
      camMsg.textContent = (err && err.name === 'NotAllowedError')
        ? 'Camera permission was denied. Allow it in the browser, or use manual entry below.'
        : 'Camera scanning is not available here. Use manual entry below.';
    });
  }

  camBtn.addEventListener('click', function () { scanning ? stopCamera() : startCamera(); });
  window.addEventListener('pagehide', stopCamera);
})();
