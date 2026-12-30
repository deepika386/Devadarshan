// Emergency page: refresh when the list of open requests changes, so urgent requests show up without a manual reload.
(function () {
  var box = document.getElementById('emgAdmin');
  if (!box) return;
  var known = box.getAttribute('data-signature');
  setInterval(function () {
    fetch(box.getAttribute('data-poll'), {credentials: 'same-origin'}).then(function (r) { return r.json(); }).then(function (d) {
      var now = JSON.stringify(d.signature.map(function (s) { return s[0]; }));
      if (now !== known) { window.location.reload(); }
    }).catch(function () {});
  }, 20000);
})();
