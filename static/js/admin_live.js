// Admin dashboard: swap in a freshly rendered overview every 15 seconds (no manual reload). Paused while the tab is hidden.
(function () {
  var box = document.getElementById('adminLive');
  if (!box) return;
  var busy = false;
  function refresh() {
    if (document.hidden || busy) return;
    busy = true;
    fetch(box.getAttribute('data-src'), {credentials: 'same-origin', headers: {'X-Requested-With': 'fetch'}})
      .then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) { if (html) { box.innerHTML = html; } })
      .catch(function () {})
      .then(function () { busy = false; });
  }
  setInterval(refresh, 15000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
})();
