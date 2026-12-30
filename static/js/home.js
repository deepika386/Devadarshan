// Seva categories as tabs (all categories stay visible without JavaScript), and the outlook date picker.
(function () {
  var tabs = document.getElementById('sevaTabs');
  if (tabs) {
    var buttons = tabs.querySelectorAll('button'), groups = document.querySelectorAll('.seva-group');
    var show = function (key) {
      groups.forEach(function (g) { g.hidden = g.getAttribute('data-group') !== key; });
      buttons.forEach(function (b) { b.setAttribute('aria-pressed', String(b.getAttribute('data-tab') === key)); });
    };
    buttons.forEach(function (b) { b.addEventListener('click', function () { show(b.getAttribute('data-tab')); }); });
    tabs.hidden = false;
    show(buttons[0].getAttribute('data-tab'));
  }
  var date = document.getElementById('outlookDate');
  if (date) date.addEventListener('change', function () { if (date.value) date.form.submit(); });
})();
