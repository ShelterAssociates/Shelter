(function () {
  "use strict";
  var config = JSON.parse(document.getElementById("mo-config").textContent);
  var query = new URLSearchParams(config.query);
  var box = document.getElementById("mo-cities");
  var message = document.getElementById("mo-msg");
  var combos = ["p1", "p2", "p3", "p1+p2", "p2+p3", "p1+p3", "p1+p2+p3"];

  function escapeHtml(text) {
    var span = document.createElement("span");
    span.textContent = text == null ? "" : String(text);
    return span.innerHTML;
  }

  function label(combo) {
    return combo.split("+").map(function (phase) { return phase.toUpperCase(); }).join("+");
  }

  function say(text) {
    message.textContent = text || "";
  }

  function address(base, extra) {
    var copy = new URLSearchParams(query.toString());
    Object.keys(extra || {}).forEach(function (key) { copy.set(key, extra[key]); });
    var text = copy.toString();
    return base + (text ? "?" + text : "");
  }

  function getJson(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (response) {
      return response.json().then(function (body) {
        if (!response.ok) { throw new Error(body.error || "Could not load the list."); }
        return body;
      });
    });
  }

  function combosText(row) {
    var parts = combos.filter(function (combo) { return row.combos[combo]; }).map(function (combo) {
      return escapeHtml(label(combo)) + "(" + row.combos[combo] + ")";
    });
    return parts.join(", ") || "none";
  }

  function phaseLine(phase) {
    var text = label(phase.phase) + " given " + phase.given_text;
    if (phase.carried) { text += " (" + phase.cycle + ", carried forward)"; }
    var cls = phase.carried && phase.remaining ? "mo-red" : (phase.remaining ? "" : "mo-grey");
    return '<div class="' + cls + '">' + escapeHtml(text) + "</div>";
  }

  function notes(house) {
    var lines = [];
    house.phases.forEach(function (phase) {
      if (phase.changed) { lines.push("Date changed: " + label(phase.phase) + " was " + phase.was + ", now " + phase.given_text); }
      if (phase.filed) { lines.push(label(phase.phase) + " counted here, filed " + phase.filed); }
      if (phase.backend) { lines.push("Edited after the cycle closed by " + phase.by); }
      if (phase.future) { lines.push(label(phase.phase) + " date is in the future"); }
    });
    return lines.map(function (line) { return "<div>" + escapeHtml(line) + "</div>"; }).join("");
  }

  function statusLine(phase) {
    var text = escapeHtml(label(phase.phase) + " " + phase.status);
    return "<div>" + (phase.remaining ? '<span class="mo-flag">' + text + "</span>" : '<span class="mo-grey">' + text + "</span>") + "</div>";
  }

  function challan(house) {
    var seen = {};
    house.phases.forEach(function (phase) { if (phase.remaining && phase.challan_text) { seen[phase.challan_text] = true; } });
    var names = Object.keys(seen);
    var flagged = house.unchecked ? "mo-amber" : "";
    var button = house.challan_url ? ' <a class="ph-btn mo-check" target="_blank" rel="noopener" href="' +
      escapeHtml(house.challan_url).replace(/"/g, "&quot;") + '">Check challan</a>' : "";
    return '<span class="' + flagged + '">' + escapeHtml(names.join(", ")) + "</span>" + button;
  }

  function visitButton(house) {
    return house.visit_url ? ' <a class="ph-btn mo-check" target="_blank" rel="noopener" href="' +
      escapeHtml(house.visit_url).replace(/"/g, "&quot;") + '">Check visit</a>' : "";
  }

  function houseRow(house, withSlum) {
    var cls = house.changed ? "mo-row mo-changed" : "mo-row";
    if (!house.combo) { cls += " mo-done"; }
    return '<tr class="' + cls + '"><td>' + escapeHtml(house.number) + "</td>" +
      (withSlum ? "<td>" + escapeHtml(house.slum) + "</td>" : "") +
      "<td>" + house.phases.map(statusLine).join("") + visitButton(house) + "</td>" +
      "<td>" + house.phases.map(phaseLine).join("") + "</td><td>" + challan(house) + "</td><td>" + notes(house) + "</td></tr>";
  }

  function houseTable(houses, withSlum) {
    var head = "<tr><th>House</th>" + (withSlum ? "<th>Slum</th>" : "") + "<th>Status</th><th>Material given</th><th>Challan</th><th>Notes</th></tr>";
    return '<table class="mo-table mo-houses">' + head + houses.map(function (house) { return houseRow(house, withSlum); }).join("") + "</table>";
  }

  function slumBlock(slum) {
    return '<details class="mo-slum"><summary><strong>' + escapeHtml(slum.name) + "</strong> " +
      slum.remaining + " house" + (slum.remaining === 1 ? "" : "s") + " to monitor, " + slum.monitored + " monitored" +
      (slum.carried ? ', <span class="mo-red">' + slum.carried + " from earlier cycles</span>" : "") + "</summary>" +
      (slum.houses.length ? houseTable(slum.houses, false) : "") +
      (slum.monitored_houses.length ? '<h4 class="mo-sub mo-grey">Monitored (' + slum.monitored_houses.length + ") <small>visit done, waiting for check, or accepted without a visit</small></h4>" +
        houseTable(slum.monitored_houses, false) : "") + "</details>";
  }

  function showCity(holder, id) {
    holder.innerHTML = '<p class="mo-empty">Loading</p>';
    getJson(address(config.city.replace("/0.json", "/" + id + ".json"), {})).then(function (body) {
      var html = "";
      if (body.changed.length) {
        html += '<h3 class="mo-sub">Date changed (' + body.changed.length + "), also listed under their slum</h3>" + houseTable(body.changed, true);
      }
      html += body.slums.map(slumBlock).join("") || '<p class="mo-empty">No household to show here.</p>';
      holder.innerHTML = html;
    }).catch(function (error) { holder.textContent = error.message; });
  }

  function cityRow(row, one) {
    var tr = document.createElement("tr");
    tr.className = "mo-city";
    tr.innerHTML = "<td><button type=\"button\" class=\"mo-link\">" + escapeHtml(row.name) + "</button></td><td>" + row.slums +
      "</td><td><strong>" + row.remaining + "</strong></td><td>" + row.monitored + "</td><td>" + combosText(row) + "</td><td class=\"" + (row.carried ? "mo-red" : "") + "\">" +
      row.carried + "</td><td>" + row.changed + "</td>";
    var detail = document.createElement("tr");
    var cell = document.createElement("td");
    cell.colSpan = 7;
    detail.hidden = true;
    detail.appendChild(cell);
    tr.querySelector("button").addEventListener("click", function () {
      detail.hidden = !detail.hidden;
      if (!detail.hidden && !cell.firstChild) { showCity(cell, row.id); }
    });
    return [tr, detail, one];
  }

  function showSummary(body) {
    var table = document.createElement("table");
    table.className = "mo-table";
    table.innerHTML = "<tr><th>City</th><th>Slums</th><th>Houses to monitor</th><th>Houses monitored</th><th>By phases still to do</th><th>With phases from earlier cycles</th><th>Date changed</th></tr>";
    body.cities.forEach(function (row) {
      var parts = cityRow(row, body.cities.length === 1);
      table.appendChild(parts[0]);
      table.appendChild(parts[1]);
      if (parts[2]) { parts[0].querySelector("button").click(); }
    });
    box.innerHTML = "";
    var none = body.cities.every(function (row) { return !row.slums; });
    if (config.narrowed && none) { box.innerHTML = '<p class="mo-empty">No household matches these filters.</p>'; return; }
    if (!body.cities.length) { box.innerHTML = '<p class="mo-empty">No household to show for this cycle.</p>'; return; }
    box.appendChild(table);
  }

  function load() {
    getJson(address(config.summary, {})).then(showSummary).catch(function (error) { box.textContent = error.message; });
  }

  document.getElementById("mo-export-remaining").href = address(config.export, { scope: "remaining" });
  document.getElementById("mo-export-view").href = address(config.export, { scope: "view" });

  document.querySelectorAll("[data-mo-submit]").forEach(function (field) {
    field.addEventListener("change", function () { field.form.submit(); });
  });

  var refresh = document.getElementById("mo-refresh");
  if (refresh) {
    refresh.addEventListener("click", function () {
      refresh.disabled = true;
      say("Rebuilding from the latest sync");
      fetch(config.refresh.replace("/0/", "/" + refresh.dataset.city + "/"), { method: "POST", credentials: "same-origin" })
        .then(function (response) { return response.json().then(function (body) { return { ok: response.ok, body: body }; }); })
        .then(function (result) {
          if (!result.ok) { throw new Error(result.body.error || "Could not refresh."); }
          say("Done. Reloading.");
          window.location.reload();
        }).catch(function (error) { say(error.message); refresh.disabled = false; });
    });
  }

  var sync = document.getElementById("mo-sync");
  if (sync) {
    var syncLine = document.getElementById("mo-sync-status");
    var syncedLine = document.getElementById("mo-synced");
    var watching = false;
    var timer = null;

    function syncUrl(base) { return base.replace("/0.json", "/" + sync.dataset.city + ".json"); }

    function showSync(body) {
      syncLine.textContent = body.text || "";
      syncLine.className = "mo-msg" + (body.state === "failed" ? " mo-red" : "");
      if (body.last_synced) { syncedLine.textContent = "Last synced from AVNI: " + body.last_synced + "."; }
      var busy = body.state === "queued" || body.state === "running";
      sync.disabled = busy;
      if (busy) { watching = true; }
      return busy;
    }

    function poll() {
      getJson(syncUrl(config.sync_status)).then(function (body) {
        var busy = showSync(body);
        if (busy) { timer = window.setTimeout(poll, 10000); return; }
        if (watching && body.state === "done") { watching = false; load(); }
        watching = false;
      }).catch(function (error) { syncLine.textContent = error.message; timer = window.setTimeout(poll, 10000); });
    }

    sync.addEventListener("click", function () {
      sync.disabled = true;
      syncLine.className = "mo-msg";
      syncLine.textContent = "Queuing";
      fetch(syncUrl(config.sync), { method: "POST", credentials: "same-origin" })
        .then(function (response) { return response.json().then(function (body) { return { ok: response.ok, body: body }; }); })
        .then(function (result) {
          if (!result.ok) { throw new Error(result.body.error || "Could not queue the sync."); }
          showSync(result.body);
          watching = true;
          timer = window.setTimeout(poll, 10000);
        }).catch(function (error) { syncLine.textContent = error.message; syncLine.className = "mo-msg mo-red"; sync.disabled = false; });
    });
    poll();
  }

  function loadUnassigned() {
    var body = document.getElementById("mo-unassigned-body");
    if (!body || !config.unassigned) { return; }
    getJson(address(config.unassigned, {})).then(function (data) {
      document.getElementById("mo-unassigned-count").textContent = data.cities.length + " cit" + (data.cities.length === 1 ? "y" : "ies");
      body.innerHTML = data.cities.map(function (row) {
        return "<p><strong>" + escapeHtml(row.city) + "</strong>: " + row.houses + " house" + (row.houses === 1 ? "" : "s") + " to monitor</p>";
      }).join("") || '<p class="mo-empty">Every city has a team leader.</p>';
    }).catch(function (error) { body.textContent = error.message; });
  }

  load();
  loadUnassigned();
}());
