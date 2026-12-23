/* Reports → Donor Report tab: the donor projects with their months, a search box, and the form that
 * makes a new donor project. Loaded by reports/templates/report_scripts.html after slum_picker.js.
 * Text is only ever set with textContent. */
(function () {
  "use strict";
  var section = document.getElementById("donor_report");
  if (!section) return;

  var search = document.getElementById("dr-search");
  var form = document.getElementById("dr-new");
  var problem = document.getElementById("dr-new-problem");
  var picker = window.donorSlumPicker(document.getElementById("dr-slums"));

  if (search) {
    search.addEventListener("input", function () {
      var text = search.value.trim().toLowerCase();
      var shown = 0;
      section.querySelectorAll(".dr-project").forEach(function (project) {
        var match = project.dataset.search.indexOf(text) >= 0;
        project.hidden = !match;
        if (match) shown += 1;
      });
      document.getElementById("dr-none").hidden = shown > 0;
    });
  }

  function say(text) {
    problem.textContent = text;
    problem.hidden = !text;
  }

  document.getElementById("dr-new-open").addEventListener("click", function () {
    form.hidden = false;
    say("");
    document.getElementById("dr-sponsor-project").focus();
  });
  document.getElementById("dr-new-cancel").addEventListener("click", function () { form.hidden = true; });

  document.getElementById("dr-new-create").addEventListener("click", function () {
    var button = this;
    var body = {
      sponsor_project: Number(document.getElementById("dr-sponsor-project").value) || null,
      start: document.getElementById("dr-start").value,
      end: document.getElementById("dr-end").value,
      locations: picker.ids()
    };
    button.disabled = true;
    say("");
    fetch(form.dataset.url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    })
      .then(function (answer) { return answer.json().then(function (data) { return { ok: answer.ok, data: data }; }); })
      .then(function (result) {
        if (result.ok) {
          window.location.hash = "donor_report";
          window.location.reload();
          return;
        }
        var problems = result.data.problems || {};
        say(result.data.message || Object.keys(problems).map(function (key) { return problems[key]; }).join(" "));
        button.disabled = false;
      })
      .catch(function () {
        say("The project could not be created. Check the connection and try again.");
        button.disabled = false;
      });
  });

  // Brought back by the browser's Back button from its memory: a month may have been finished since.
  window.addEventListener("pageshow", function (event) { if (event.persisted) window.location.reload(); });

  // Opens this tab when the address ends in #donor_report (the editor's back link, or after creating a
  // project). switchReport is the page's own tab function (report_scripts.html), defined before this file runs.
  function openFromLink() {
    var tab = document.querySelector('.reports-tab[data-report="donor_report"]');
    if (tab && window.location.hash === "#donor_report" && typeof window.switchReport === "function") {
      window.switchReport("donor_report", tab);
    }
  }
  openFromLink();
  window.addEventListener("hashchange", openFromLink);
})();
