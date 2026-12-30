// Small shared behaviours: mobile menu, dismissible messages, confirm dialogs.
(function () {
  var toggle = document.getElementById('navToggle');
  var nav = document.getElementById('nav');
  if (toggle && nav) {
    toggle.addEventListener('click', function () {
      var open = nav.classList.toggle('open');
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }
  document.querySelectorAll('[data-dismiss]').forEach(function (b) {
    b.addEventListener('click', function () { b.closest('.flash').remove(); });
  });
  document.querySelectorAll('form[data-confirm]').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      if (!window.confirm(f.getAttribute('data-confirm'))) e.preventDefault();
    });
  });
})();

// Notification bell: refresh the unread count every 45 seconds (only when the tab is visible).
(function () {
  var bell = document.getElementById('bell');
  if (!bell) return;
  setInterval(function () {
    if (document.hidden) return;
    fetch('/api/notifications', {credentials: 'same-origin'}).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
      if (!d) return;
      var c = document.getElementById('bellCount');
      if (d.unread > 0) {
        if (!c) { c = document.createElement('span'); c.id = 'bellCount'; c.className = 'badge-count'; bell.appendChild(document.createTextNode(' ')); bell.appendChild(c); }
        c.textContent = d.unread;
      } else if (c) { c.remove(); }
    }).catch(function () {});
  }, 45000);
})();
