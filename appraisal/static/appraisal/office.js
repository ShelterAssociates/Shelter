/* Results and set-up pages of the appraisal. Every page works by its forms alone; this adds rows, asks before a big step,
   filters lists while typing, and shows only the fields a question type needs. */
(function () {
  "use strict";

  function all(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }
  function json(id) { var found = document.getElementById(id); return found ? JSON.parse(found.textContent) : {}; }

  /* Ask first: <form data-sure="Title?" data-text="..." data-yes="Do it"> */
  var dialog = document.getElementById("ao-sure"), waiting = null, changed = false;
  function ask(form, title, text, yes) {
    if (!dialog.showModal) { if (yes ? window.confirm(title + "\n" + text) : window.alert(text)) agree(form); return; }
    document.getElementById("ao-sure-title").textContent = title;
    document.getElementById("ao-sure-text").textContent = text;
    document.getElementById("ao-sure-yes").textContent = yes;
    document.getElementById("ao-sure-yes").hidden = !yes;
    waiting = form;
    dialog.showModal();
  }
  function agree(form) {
    form.dataset.agreed = "1";
    if (form.requestSubmit) form.requestSubmit(); else { changed = false; form.submit(); }
  }
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (changed && !form.hasAttribute("data-leave")) {
      event.preventDefault();
      ask(form, "Save first", "Something on this page is changed and not saved. Save it, then press this button again.", "");
      return;
    }
    if (form.dataset.sure && !form.dataset.agreed) {
      var picked = form.querySelector("input[data-text]:checked");
      event.preventDefault();
      ask(form, form.dataset.sure, picked ? picked.dataset.text : form.dataset.text, form.dataset.yes);
      return;
    }
    if (form.dataset.sent) { event.preventDefault(); return; }
    if (form.method === "post") form.dataset.sent = "1";
    changed = false;
  });
  window.addEventListener("pageshow", function () { all("form").forEach(function (form) { delete form.dataset.sent; delete form.dataset.agreed; }); });
  document.getElementById("ao-sure-no").addEventListener("click", function () { dialog.close(); });
  document.getElementById("ao-sure-yes").addEventListener("click", function () {
    dialog.close();
    agree(waiting);
  });

  /* Rows that can be added, moved up and removed. */
  function count(box) {
    var add = box.querySelector("[data-add]");
    add.hidden = box.querySelectorAll("[data-row]").length >= Number(box.dataset.most || 99);
    box.dispatchEvent(new CustomEvent("rows"));
  }
  function addRow(box) {
    var row = document.importNode(box.querySelector("template").content, true);
    box.querySelector("[data-list]").appendChild(row);
    count(box);
    return box.querySelector("[data-list]").lastElementChild;
  }
  all("[data-rows]").forEach(function (box) {
    box.addEventListener("click", function (event) {
      var button = event.target.closest("button"), row = event.target.closest("[data-row]");
      if (!button) return;
      if (button.hasAttribute("data-add")) addRow(box).querySelector("select, input:not([type=hidden])").focus();
      else if (row && button.hasAttribute("data-remove")) { row.remove(); count(box); box.querySelector("[data-add]").focus(); }
      else if (row && button.hasAttribute("data-up") && row.previousElementSibling) { row.parentNode.insertBefore(row, row.previousElementSibling); button.focus(); }
      else return;
      changed = Boolean(box.closest("[data-leave]"));
    });
    count(box);
  });

  /* Leaving with unsaved changes. */
  all("[data-leave]").forEach(function (form) { form.addEventListener("input", function () { changed = true; }); });
  window.addEventListener("beforeunload", function (event) { if (changed) { event.preventDefault(); event.returnValue = ""; } });

  /* Filter a list while typing. */
  all("[data-find]").forEach(function (box) {
    var rows = all(box.dataset.find), line = box.parentNode.querySelector("[data-found]");
    box.addEventListener("input", function () {
      var wanted = box.value.trim().toLowerCase(), shown = 0;
      rows.forEach(function (row) { row.hidden = row.dataset.words.indexOf(wanted) < 0; shown += row.hidden ? 0 : 1; });
      line.textContent = wanted ? shown + " found" : "";
    });
  });

  /* On a phone the filters start folded, unless one is on. */
  if (window.matchMedia("(max-width: 760px)").matches) all("details[data-fold]").forEach(function (one) { one.open = false; });

  /* Results: a picked filter shows at once. */
  all("form[data-go] select").forEach(function (box) { box.addEventListener("change", function () { box.form.submit(); }); });

  all("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var box = button.parentNode.querySelector("input"), words = button.textContent;
      function done() { button.textContent = "Copied"; window.setTimeout(function () { button.textContent = words; }, 2000); }
      box.select();
      if (navigator.clipboard) navigator.clipboard.writeText(box.value).then(done, function () { document.execCommand("copy"); done(); });
      else { document.execCommand("copy"); done(); }
    });
  });

  /* One question: fields of the picked type only, and the usual answers for it. */
  var question = document.getElementById("question");
  if (!question) return;
  var kind = question.querySelector("[name=kind]"), options = question.querySelector(".ao-options"), usual = json("option-defaults");
  var answers = json("source-options"), dates = json("source-dates"), conditions = document.getElementById("conditions"), untouched = true;

  function fit() {
    all("[data-kinds]", question).forEach(function (one) { one.hidden = one.dataset.kinds.split(" ").indexOf(kind.value) < 0; });
  }
  function fillUsual() {
    var wanted = usual[kind.value] || [];
    if (!untouched && options.querySelector("[data-row]")) return;
    all("[data-row]", options).forEach(function (row) { row.remove(); });
    wanted.forEach(function (option) {
      var row = addRow(options);
      row.querySelector("[name=option_code]").value = option.code;
      row.querySelector("[name=option_en]").value = option.en;
      row.querySelector("[name=option_mr]").value = option.mr;
      row.querySelector("[name=option_points]").value = option.points;
    });
  }
  options.addEventListener("input", function () { untouched = false; });
  kind.addEventListener("change", function () { fit(); fillUsual(); });
  fit();

  /* A condition on a question with answers to pick from offers those answers. */
  function dress(row) {
    var source = row.querySelector("[name=rule_source]").value, test = row.querySelector("[name=rule_test]").value;
    var box = row.querySelector("[name=rule_value]"), pick = row.querySelector("[data-answers]"), list = answers[source];
    box.type = dates.indexOf(source) < 0 ? "text" : "date";
    box.hidden = test === "answered" || Boolean(list);
    pick.hidden = test === "answered" || !list;
    if (!list) return;
    pick.textContent = "";
    list.forEach(function (one) { var option = document.createElement("option"); option.value = one[0]; option.textContent = one[1]; pick.appendChild(option); });
    if (list.some(function (one) { return one[0] === box.value; })) pick.value = box.value;
    else box.value = pick.value;
  }
  function dressAll() {
    var rows = all("[data-row]", conditions);
    rows.forEach(dress);
    document.getElementById("match").hidden = rows.length < 2;
  }
  conditions.addEventListener("change", function (event) {
    var row = event.target.closest("[data-row]");
    if (event.target.hasAttribute("data-answers")) row.querySelector("[name=rule_value]").value = event.target.value;
    dress(row);
  });
  conditions.addEventListener("rows", dressAll);
  dressAll();
}());
