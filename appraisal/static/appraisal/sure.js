/* Asks before a form that can be sent only once. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-sure]"), dialog = document.getElementById("ap-sure"), opened = 0;
  if (!form || !dialog) return;
  /* A text that is not sent yet outlives a change of the language. */
  var text = form.querySelector("textarea"), languages = document.querySelector(".ap-languages"), place = "appraisal-unsent " + location.pathname;
  if (text && languages) try {
    text.value = text.value || sessionStorage.getItem(place) || "";
    sessionStorage.removeItem(place);
    languages.addEventListener("submit", function () { sessionStorage.setItem(place, text.value); });
  } catch (error) { /* a phone that stores nothing */ }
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
