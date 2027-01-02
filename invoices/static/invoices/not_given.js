/* Completed houses whose material was not given: the filters ask the server for the list, the address and the Excel link
   follow them. Every value goes on the page as text. */
(function () {
  "use strict";
  var form = document.getElementById("inv-ng");
  if (!form) { return; }
  var body = document.getElementById("inv-ng-rows"), card = document.getElementById("inv-ng-card");
  var count = document.getElementById("inv-ng-count"), file = document.getElementById("inv-ng-file");
  var clearLink = document.getElementById("inv-ng-clear");
  var skeleton = body.innerHTML, asked = 0, typing = null;

  function cell(row, value) {
    var td = document.createElement("td");
    if (typeof value === "string") { td.textContent = value; } else { td.appendChild(value); }
    row.appendChild(td);
    return td;
  }

  function billsOf(bills) {
    var box = document.createDocumentFragment();
    bills.forEach(function (bill, index) {
      if (index) { box.appendChild(document.createTextNode(", ")); }
      if (!bill.url) { box.appendChild(document.createTextNode(bill.number)); return; }
      var link = document.createElement("a");
      link.href = bill.url;
      link.textContent = bill.number;
      link.setAttribute("aria-label", "Open bill " + bill.number);
      box.appendChild(link);
    });
    return box;
  }

  function message(text, retry) {
    body.textContent = "";
    var row = document.createElement("tr"), td = cell(row, text);
    td.colSpan = 6;
    td.className = "inv-muted";
    if (retry) {
      var again = document.createElement("button");
      again.type = "button";
      again.className = "inv-btn inv-btn--sm";
      again.textContent = "Try again";
      again.addEventListener("click", load);
      td.appendChild(document.createTextNode(" "));
      td.appendChild(again);
    }
    body.appendChild(row);
  }

  function draw(found, filtered) {
    var rows = document.createDocumentFragment();
    found.rows.forEach(function (house) {
      var row = document.createElement("tr");
      cell(row, house.slum);
      cell(row, house.house);
      cell(row, house.completed).className = "inv-nowrap";
      cell(row, house.not_given);
      cell(row, billsOf(house.bills));
      cell(row, house.comment).className = "inv-ng-comment";
      rows.appendChild(row);
    });
    if (!found.houses) {
      message(filtered ? "No house matches." : "No completed house without material in this or the last financial year. Choose Every date for older ones.");
    } else {
      body.textContent = "";
      body.appendChild(rows);
    }
    count.textContent = found.houses + (found.houses === 1 ? " house" : " houses") +
      (found.billed ? ", " + found.billed + (found.billed === 1 ? " has" : " have") + " a bill for it" : "");
  }

  function load() {
    var query = ["city", "cycle", "from", "to", "phase", "bill", "house"].map(function (name) { return [name, form.elements[name].value.trim()]; })
      .filter(function (pair) { return pair[1] && !(form.elements[pair[0]].parentNode.hidden); });
    var text = query.map(function (pair) { return pair[0] + "=" + encodeURIComponent(pair[1]); }).join("&");
    var filtered = query.length > 1, run = asked += 1;
    clearTimeout(typing);
    window.history.replaceState(null, "", "?" + text);
    file.href = form.getAttribute("data-file") + "?" + text;
    clearLink.hidden = !filtered;
    body.innerHTML = skeleton;   // the page's own markup, no data in it
    card.setAttribute("aria-busy", "true");
    count.textContent = "Loading the houses…";
    fetch(form.getAttribute("data-list") + "?" + text, { credentials: "same-origin", headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (answer) {
        return answer.json().catch(function () { return {}; }).then(function (found) {
          if (!answer.ok) { throw new Error(found.error || ""); }
          return found;
        });
      })
      .then(function (found) { if (run === asked) { draw(found, filtered); } })
      .catch(function (problem) {
        if (run !== asked) { return; }
        count.textContent = "";
        message(problem instanceof TypeError || !problem.message ? "The list could not be loaded." : problem.message, true);
      })
      .then(function () { if (run === asked) { card.setAttribute("aria-busy", "false"); } });
  }

  function showDates() {
    var custom = form.elements.cycle.value === "custom";
    form.elements.from.parentNode.hidden = form.elements.to.parentNode.hidden = !custom;
  }

  form.elements.cycle.addEventListener("change", showDates);
  form.addEventListener("submit", function (event) { event.preventDefault(); load(); });
  Array.prototype.forEach.call(form.querySelectorAll("select"), function (select) { select.addEventListener("change", load); });
  ["from", "to"].forEach(function (name) { form.elements[name].addEventListener("change", load); });
  form.elements.house.addEventListener("input", function () { clearTimeout(typing); typing = setTimeout(load, 350); });
  load();
}());
