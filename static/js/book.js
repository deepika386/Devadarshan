// Show the demo amount as the number of visitors changes (the server recalculates it anyway).
(function () {
  var sel = document.getElementById('visitors');
  var out = document.getElementById('demoTotal');
  if (!sel || !out) return;
  var rate = parseInt(out.getAttribute('data-rate'), 10) || 0;
  function update() { out.textContent = '\u20B9' + (rate * parseInt(sel.value, 10)); }
  sel.addEventListener('change', update);
  update();
})();

// Annaprasadam places are limited per slot: tell the devotee early (the server checks again when booking).
(function () {
  var box = document.getElementById('annaprasadam'), note = document.getElementById('annaNote');
  var vis = document.getElementById('visitors');
  if (!box || !note) return;
  function update() {
    var r = document.querySelector('input[name="slot_id"]:checked');
    var left = r ? parseInt(r.getAttribute('data-anna-left'), 10) : NaN;
    var need = vis ? parseInt(vis.value, 10) : 1;
    var bad = box.checked && !isNaN(left) && left < need;
    note.hidden = !bad;
    note.textContent = bad ? (left === 0 ? 'Annaprasadam is fully reserved for this slot.' : 'Only ' + left + ' Annaprasadam place(s) left for this slot.') : '';
  }
  box.addEventListener('change', update);
  if (vis) vis.addEventListener('change', update);
  document.querySelectorAll('input[name="slot_id"]').forEach(function (i) { i.addEventListener('change', update); });
})();
