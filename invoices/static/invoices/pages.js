/* Small helpers for the invoices pages: a select marked data-autosubmit submits its form; data-confirm asks first (with data-confirm-with only
   when that field is filled, as the server says what is missing);
   a search box marked data-filter hides the rows or cards of its target that do not contain what was typed, and
   remembers it for the next visit. */
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("[data-autosubmit]"), function (select) {
    select.addEventListener("change", function () { if (select.form) { select.form.submit(); } });
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-confirm]"), function (button) {
    button.addEventListener("click", function (event) {
      var needs = button.getAttribute("data-confirm-with");
      if (needs && !button.form.elements[needs].value) { return; }
      if (!window.confirm(button.getAttribute("data-confirm"))) { event.preventDefault(); }
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-toggle]"), function (button) {
    button.addEventListener("click", function () {
      var target = document.querySelector(button.getAttribute("data-toggle"));
      if (!target) { return; }
      var group = button.getAttribute("data-group");
      if (group && target.hidden) {
        Array.prototype.forEach.call(document.querySelectorAll("[data-group='" + group + "']"), function (other) {
          var panel = document.querySelector(other.getAttribute("data-toggle"));
          if (panel && panel !== target) { panel.hidden = true; other.setAttribute("aria-expanded", "false"); }
        });
      }
      target.hidden = !target.hidden;
      Array.prototype.forEach.call(document.querySelectorAll("[data-toggle='" + button.getAttribute("data-toggle") + "']"), function (same) {
        same.setAttribute("aria-expanded", String(!target.hidden));
      });
      var first = !target.hidden && target.querySelector("select, input:not([type=hidden])");
      if (first) { first.focus(); }
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-with-gst]"), function (note) {
    var form = note.closest("form"), rate = form.querySelector("[data-rate]"), gst = form.querySelector("[data-gst]");
    function show() {
      var value = Number(String(rate.value).replace(/,/g, "")), percent = Number(gst.value);
      note.textContent = rate.value.trim() && value > 0 ? "= ₹" + (value * (1 + percent / 100)).toLocaleString("en-IN",
        { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " with GST" : "";
    }
    rate.addEventListener("input", show);
    gst.addEventListener("change", show);
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-check-all]"), function (all) {
    all.addEventListener("change", function () {
      var rows = document.querySelector(all.getAttribute("data-check-all"));
      Array.prototype.forEach.call(rows.querySelectorAll("tr:not([hidden]) input[type=checkbox]"), function (box) { box.checked = all.checked; });
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-autosubmit-file]"), function (input) {
    input.addEventListener("change", function () { if (input.files.length) { input.form.submit(); } });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-close-popup]"), function (button) {
    var popup = button.closest(".inv-popup");
    function close() { popup.hidden = true; }
    button.addEventListener("click", close);
    document.addEventListener("keydown", function (event) { if (event.key === "Escape" && !popup.hidden) { close(); } });
  });

  function store() {
    try { return window.localStorage; } catch (error) { return null; }
  }

  Array.prototype.forEach.call(document.querySelectorAll("[data-filter]"), function (input) {
    var target = document.querySelector(input.getAttribute("data-filter"));
    var empty = document.querySelector(input.getAttribute("data-filter-empty"));
    var key = "invoices-search:" + window.location.pathname + input.getAttribute("data-filter");
    if (!target) { return; }
    function apply() {
      var words = input.value.toLowerCase().split(/[\s,]+/).filter(Boolean), shown = 0;
      Array.prototype.forEach.call(target.children, function (item) {
        var text = item.textContent.toLowerCase();
        var match = words.every(function (word) { return text.indexOf(word) >= 0; });
        item.hidden = !match;
        if (match) { shown += 1; }
      });
      if (empty) { empty.hidden = shown > 0 || !words.length; }
      var saved = store();
      if (saved) { if (input.value) { saved.setItem(key, input.value); } else { saved.removeItem(key); } }
    }
    var saved = store();
    if (saved && saved.getItem(key)) { input.value = saved.getItem(key); }
    input.addEventListener("input", apply);
    if (input.value) { apply(); }
  });
}());
