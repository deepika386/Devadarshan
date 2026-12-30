// Open the checkout as a true modal window. Without JavaScript the <dialog open> still shows on the page.
(function () {
  var d = document.getElementById('checkout');
  if (!d || !d.showModal) return;
  d.removeAttribute('open');
  d.showModal();
  // Escape must not silently hide an unpaid booking: the devotee chooses Pay Now, Cancel or Decide later.
  d.addEventListener('cancel', function (e) { e.preventDefault(); });
  d.addEventListener('close', function () { d.showModal(); });
  // One click, one payment.
  var form = d.querySelector('form');
  form.addEventListener('submit', function () {
    setTimeout(function () { form.querySelectorAll('button').forEach(function (b) { b.disabled = true; }); }, 0);
  });
})();

// Countdown for the booking hold. The server enforces the real expiry.
(function () {
  var box = document.getElementById('holdMsg');
  var clock = document.getElementById('holdClock');
  if (!box || !clock) return;
  var left = parseInt(box.getAttribute('data-seconds'), 10) || 0;
  function tick() {
    if (left <= 0) {
      clock.textContent = 'no time';
      box.textContent = 'This hold has run out. Reload the page, or book the slot again.';
      return;
    }
    var m = Math.floor(left / 60), s = left % 60;
    clock.textContent = m + ':' + (s < 10 ? '0' : '') + s;
    left -= 1;
    setTimeout(tick, 1000);
  }
  tick();
})();
