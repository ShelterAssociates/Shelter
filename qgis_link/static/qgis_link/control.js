/* Small helps for the QGIS plugin page. Every form works without this file. */
(function () {
  "use strict";

  var current = document.querySelector(".ql-tabs .is-current");
  if (current) current.parentNode.scrollLeft = current.offsetLeft - 16;

  document.querySelectorAll("[data-ql-group]").forEach(function (group) {
    var tick = group.querySelector("[data-ql-group-tick]");
    var columns = group.querySelectorAll("input[name=columns]");
    var shared = group.querySelector("[data-ql-shared]");
    var buttons = group.querySelector("[data-ql-ticks]");

    function count() {
      if (shared) shared.textContent = group.querySelectorAll("input[name=columns]:checked").length;
    }

    if (buttons) buttons.hidden = false;
    group.addEventListener("click", function (event) {
      var which = event.target.getAttribute("data-ql-tick");
      if (!which) return;
      columns.forEach(function (box) { box.checked = which === "all"; });
      if (which === "all") tick.checked = true;
      count();
    });
    group.addEventListener("change", function (event) {
      /* A column counts only in a ticked group, so ticking one ticks its group. */
      if (event.target.name === "columns" && event.target.checked) tick.checked = true;
      count();
    });
  });

  /* A second press while the first is on its way does nothing. */
  document.querySelectorAll(".ql-page form[method=post]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.getAttribute("data-ql-sent")) event.preventDefault();
      form.setAttribute("data-ql-sent", "1");
    });
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll("form[data-ql-sent]").forEach(function (form) { form.removeAttribute("data-ql-sent"); });
  });
})();
