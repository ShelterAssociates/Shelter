/* Results: downloads every report of the list, one after the other, so that no request takes long. */
(function () {
  "use strict";

  var button = document.getElementById("reports-all"), line = document.getElementById("reports-line"), running = false;
  var left = Array.prototype.slice.call(document.querySelectorAll("[data-report]"));
  if (!button || !window.fetch || !window.URL || !URL.createObjectURL) return;
  button.hidden = document.getElementById("reports-help").hidden = false;

  function nameOf(response) {
    var found = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get("Content-Disposition") || "");
    return found ? decodeURIComponent(found[1]) : "Appraisal report.pdf";
  }
  function keep(name, blob) {
    var link = document.createElement("a"), address = URL.createObjectURL(blob);
    link.href = address;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(function () { URL.revokeObjectURL(address); }, 60000);
  }
  function one(row) {
    return fetch(row.dataset.report, { credentials: "same-origin", redirect: "error" }).then(function (response) {
      if (!response.ok || (response.headers.get("Content-Type") || "").indexOf("application/pdf") !== 0) throw new Error("no report");
      return response.blob().then(function (blob) { keep(nameOf(response), blob); });
    });
  }
  button.addEventListener("click", function () {
    var all = left.length, failed = [], place = 0;
    if (running) return;
    running = button.disabled = true;
    function next() {
      if (place === all) {
        left = failed;
        running = button.disabled = false;
        button.hidden = !failed.length;
        button.textContent = "Try the missing ones again (" + failed.length + ")";
        line.textContent = failed.length ? (all - failed.length) + " of " + all + " downloaded. Not made: " + failed.map(function (row) { return row.textContent; }).join(", ") + "."
          : "All " + all + " reports are downloaded.";
        return;
      }
      var row = left[place];
      place += 1;
      line.textContent = "Making " + place + " of " + all + ": " + row.textContent;
      one(row).catch(function () { failed.push(row); }).then(function () { window.setTimeout(next, 400); });
    }
    next();
  });
  window.addEventListener("beforeunload", function (event) { if (running) { event.preventDefault(); event.returnValue = ""; } });
}());
