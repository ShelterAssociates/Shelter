/* Asks before a form that can be sent only once. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-sure]"), dialog = document.getElementById("ap-sure"), opened = 0;
  if (!form || !dialog) return;
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (!dialog.showModal) {
      if (window.confirm(dialog.querySelector("h2").textContent + "\n" + dialog.querySelector("p").textContent)) form.submit();
      return;
    }
    opened = Date.now();
    dialog.showModal();
  });
  document.getElementById("ap-sure-no").addEventListener("click", function () { dialog.close(); });
  document.getElementById("ap-sure-yes").addEventListener("click", function () {
    if (Date.now() - opened < 500) return;  // the second tap of a double tap
    this.disabled = true;
    form.submit();
  });
}());
