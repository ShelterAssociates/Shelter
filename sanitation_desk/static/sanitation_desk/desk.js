/* Sanitation desk: slum page (challan list, editor, review, save), notes, change log helpers.
 * State that must survive Back and reload lives in the URL (tab, filters, open challans); unsaved edits are
 * kept per challan in sessionStorage and are never treated as saved.
 * Every stored value reaches the page through esc() or .text(); no inline handlers (CSP). */
(function ($) {
  "use strict";

  var configEl = document.getElementById("sd-config");
  if (!configEl) return;
  var config = JSON.parse(configEl.textContent);
  var urls = config.urls;

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function loggedOut(xhr) {
    /* The login ran out: the server answered with its login page instead of data. */
    /* jQuery reports a page of HTML where JSON was asked for as "parsererror" with status 200 */
    return !!xhr && xhr.status === 200 && (xhr.statusText === "parsererror" || /^\s*</.test(xhr.responseText || ""));
  }
  function staleForm(xhr) {
    /* Logged in again in another tab: this page's security token is out of date. */
    return !!xhr && xhr.status === 403 && !(xhr.responseJSON && xhr.responseJSON.error) && /csrf/i.test(xhr.responseText || "");
  }
  function nothingSent(xhr) {
    /* The request was refused before it did anything. */
    return !!xhr && (xhr.status === 400 || xhr.status === 403 || xhr.status === 409 || xhr.status === 429 || loggedOut(xhr) || staleForm(xhr));
  }
  function message(xhr, plain) {
    if (xhr && xhr.responseJSON && xhr.responseJSON.error) return xhr.responseJSON.error;
    if (loggedOut(xhr)) return "Your login has ended. Reload this page and log in again; nothing was changed.";
    if (staleForm(xhr)) return "This page is out of date (you logged in again in another tab). Reload it; nothing was changed.";
    if (xhr && xhr.status === 403) return "You do not have access to this.";
    if (xhr && xhr.status === 0) return "The server could not be reached. Check the connection and try again.";
    return "Something went wrong (" + (xhr ? xhr.status : "no answer") + ")." + (plain ? "" : " Nothing was changed.");
  }
  function getJSON(url, data) {
    return $.ajax({ url: url, data: data, dataType: "json", headers: { "X-Requested-With": "XMLHttpRequest" } });
  }
  function postJSON(url, body) {
    return $.ajax({ url: url, method: "POST", data: JSON.stringify(body || {}), contentType: "application/json", dataType: "json" });
  }
  function plural(count, one, many) { return count + " " + (count === 1 ? one : many); }
  // One paper challan with two phases is entered once per phase (same number): name the other phase(s).
  function alsoFor(row) {
    return (row.also_for || []).length ? '<div class="sd-muted">also entered for ' + esc(row.also_for.join(", ")) + "</div>" : "";
  }
  function dayText(iso) {
    /* YYYY-MM-DD as the desk writes every date: DD-MM-YYYY */
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ""));
    return m ? m[3] + "-" + m[2] + "-" + m[1] : "";
  }
  function nowText() {
    var d = new Date(Date.now() + 330 * 60000).toISOString();
    return dayText(d.slice(0, 10)) + " " + d.slice(11, 16);
  }
  function today() { return new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10); }       // the day in India, as YYYY-MM-DD

  /* ---- slum search, on every desk page ---------------------------------------------------- */
  if (window.SlumSearch && document.getElementById("sd-slum-input")) {
    window.SlumSearch.create({
      index: window.SlumSearch.readIndex("sd-slum-index"), $input: $("#sd-slum-input"), $results: $("#sd-slum-results"),
      prefix: "ac-slum-search",
      onPick: function (row) { window.location.href = urls.home + "slum/" + encodeURIComponent(row.id) + "/"; },
    });
    $(document).on("keydown", function (event) {
      if (event.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) {
        event.preventDefault();
        $("#sd-slum-input").trigger("focus");
      }
    });
  }

  /* ---- loading: skeletons in the shape of what is coming, spinners in the buttons that wait ------ */
  var WIDTHS = [62, 88, 46, 74, 54, 80, 38, 68];
  function bar(width, extra) { return '<span class="sd-skel' + (extra ? " " + extra : "") + '" style="width:' + width + '%"></span>'; }
  function skeletonRows(columns, count) {
    var rows = "";
    for (var r = 0; r < count; r++) {
      rows += '<tr class="sd-skel-row" aria-hidden="true">';
      for (var c = 0; c < columns; c++) rows += "<td>" + (c ? bar(WIDTHS[(r + c) % WIDTHS.length]) : bar(60)) + "</td>";
      rows += "</tr>";
    }
    return rows;
  }
  function skeletonCard(fields) {
    var html = '<div class="sd-card sd-skel-card" aria-busy="true" aria-label="Reading from AVNI">' + bar(40, "sd-skel--title") + '<div class="sd-skel-form">';
    for (var i = 0; i < (fields || 4); i++) html += bar(70) + bar(WIDTHS[i % WIDTHS.length], "sd-skel--field");
    html += "</div>";
    for (var c = 0; c < 6; c++) html += '<span class="sd-skel sd-skel--chip"></span>';
    return html + "</div>";
  }
  function skeletonBlocks(count) {
    var html = '<div aria-busy="true" aria-label="Reading from AVNI">';
    for (var i = 0; i < count; i++) html += '<div class="sd-review-record">' + bar(35, "sd-skel--title") + bar(90) + "<br>" + bar(70) + "<br>" + bar(55) + "</div>";
    return html + "</div>";
  }
  function busy($button, text) { return $button.prop("disabled", true).addClass("sd-busy").text(text); }
  function idle($button, text) { return $button.prop("disabled", false).removeClass("sd-busy").text(text); }

  /* ---- change detail: settle a record whose outcome is unknown ---------------------------- */
  $(document).on("click", ".sd-recheck", function () {
    var $button = busy($(this), "Asking AVNI…");
    postJSON($button.data("url")).done(function (data) {
      window.location.reload();
    }).fail(function (xhr) { idle($button, "Check against AVNI again"); $button.after('<div class="sd-error">' + esc(message(xhr)) + "</div>"); });
  });

  /* ---- old-date corrections from a file: check every row, then apply the ready ones in small batches ---- */
  if ($("#sd-olddate-page").length) {
    var O = { rows: [], dryRun: false, applying: false };
    var PILLS = { ready: 1, verified: 1, dry_run: 1, unchanged: 1, written: 1, unverified: 1, failed: 1, conflict: 1, not_applied: 1, unknown: 1, not_sent: 1 };
    var oldPill = function (row) {
      var cls = PILLS[row.state] ? row.state : "not_ready";
      return '<span class="sd-status sd-status--' + esc(cls) + '">' + esc(row.state_label || row.state) + "</span>";
    };
    var oldRowHtml = function (row) {
      var result = row.state === "applying" ? '<span class="sd-muted">Saving…</span>' + bar(70) : oldPill(row) +
        (row.message ? '<div class="sd-muted">' + esc(row.message) + "</div>" : "") + (row.url ? '<div><a href="' + esc(row.url) + '">See the change</a></div>' : "");
      return '<tr data-line="' + esc(row.line) + '"><td>' + esc(row.line) + "</td><td>" + esc(row.slum_name || row.raw.slum) + "</td><td>" + esc(row.number) + "</td>" +
        "<td>" + esc(row.form_label) + (row.entry_day ? '<div class="sd-muted">entry of ' + esc(row.entry_day) + "</div>" : "") + "</td>" +
        "<td>" + esc(row.until_shown || "") + "</td><td>" + esc(row.reason.length > 90 ? row.reason.slice(0, 90) + "…" : row.reason) + "</td><td>" + result + "</td></tr>";
    };
    var oldRender = function () {
      $("#sd-olddate-rows").html(O.rows.map(oldRowHtml).join(""));
      var ready = O.rows.filter(function (row) { return row.state === "ready"; }).length;
      var notReady = O.rows.filter(function (row) { return row.checked !== "ready"; }).length;
      $("#sd-olddate-counts").text(plural(O.rows.length, "row", "rows") + " in the file: " + plural(O.checkedReady, "row", "rows") +
        " ready to apply, " + plural(notReady, "row", "rows") + " not ready (left out, nothing is sent for them)." +
        (O.dryRun ? " Saving is switched off on this server: applying is a dry run, checked and logged, with nothing sent to AVNI." : ""));
      $("#sd-olddate-apply").prop("disabled", !ready || O.applying).removeClass("sd-busy")
        .text(O.applying ? "Applying…" : ready ? (O.dryRun ? "Dry run: check " : "Apply to ") + plural(ready, "entry", "entries") : "Nothing to apply");
    };
    var oldError = function (text) { $("#sd-olddate-error").text(text || "").prop("hidden", !text); };
    $(window).on("beforeunload", function (event) { if (O.applying) { event.preventDefault(); event.originalEvent.returnValue = ""; } });
    $("#sd-olddate-file").on("change", function () { oldError(""); $("#sd-olddate-check").prop("disabled", !this.files || !this.files.length || O.applying); });
    $("#sd-olddate-check").on("click", function () {
      var file = $("#sd-olddate-file")[0].files[0];
      if (!file || O.applying) return;
      var $button = busy($(this), "Reading the file…"), data = new FormData();
      data.append("file", file);
      oldError(""); $("#sd-olddate-summary").text("");
      $("#sd-olddate-preview").prop("hidden", false); $("#sd-olddate-title").text("Rows in the file");
      $("#sd-olddate-counts").html(bar(60)); $("#sd-olddate-rows").html(skeletonRows(7, 6)); $("#sd-olddate-apply").prop("disabled", true);
      $.ajax({ url: urls.old_date_check, method: "POST", data: data, processData: false, contentType: false, dataType: "json",
               headers: { "X-Requested-With": "XMLHttpRequest" } }).done(function (answer) {
        O.rows = answer.rows; O.dryRun = answer.dry_run; O.checkedReady = answer.counts.ready;
        O.rows.forEach(function (row) { row.checked = row.state; });
        oldRender();
      }).fail(function (xhr) {
        $("#sd-olddate-preview").prop("hidden", true); oldError(message(xhr));
      }).always(function () { idle($button, "Check the file"); });
    });
    $("#sd-olddate-apply").on("click", function () {
      var todo = O.rows.filter(function (row) { return row.state === "ready"; });
      if (!todo.length || O.applying) return;
      var what = (O.dryRun ? "Check as a dry run " : "Allow old-date corrections in AVNI for ") + plural(todo.length, "entry", "entries") +
        "? Each is saved as its own change with its row's reason.";
      if (!window.confirm(what)) return;
      O.applying = true;
      $("#sd-olddate-check, #sd-olddate-file").prop("disabled", true);
      var size = config.apply_batch || 5, at = 0, tally = {};
      var finish = function (problem) {
        O.applying = false;
        $("#sd-olddate-file").prop("disabled", false);
        $("#sd-olddate-check").prop("disabled", !$("#sd-olddate-file")[0].files.length);
        oldRender();
        var parts = Object.keys(tally).map(function (label) { return plural(tally[label], "entry", "entries") + ": " + label.toLowerCase(); });
        $("#sd-olddate-title").text(problem ? "Stopped, with problems" : "Finished");
        $("#sd-olddate-summary").html(esc((problem ? problem + " " : "") + parts.join(" · ")) + ' · <a href="' + esc(urls.changes) + '">Change log</a>');
      };
      var next = function () {
        if (at >= todo.length) { finish(""); return; }
        var batch = todo.slice(at, at + size);
        batch.forEach(function (row) { row.state = "applying"; });
        oldRender();
        busy($("#sd-olddate-apply"), "Applying " + Math.min(at + batch.length, todo.length) + " of " + todo.length + "… keep this page open");
        postJSON(urls.old_date_apply, { rows: batch.map(function (row) { return row.raw; }) }).done(function (answer) {
          var byLine = {};
          answer.rows.forEach(function (row) { byLine[row.line] = row; });
          batch.forEach(function (row) {
            var done = byLine[row.line] || { state: "unknown", state_label: "Outcome unknown", message: "" };
            row.state = done.state; row.state_label = done.state_label; row.message = done.message; row.url = done.url || "";
            if (done.until_shown) row.until_shown = done.until_shown;
            tally[row.state_label] = (tally[row.state_label] || 0) + 1;
          });
          at += batch.length;
          next();
        }).fail(function (xhr) {
          var known = nothingSent(xhr);
          batch.forEach(function (row) {
            row.state = known ? "not_sent" : "unknown"; row.state_label = known ? "Not sent" : "Outcome unknown";
            row.message = known ? message(xhr) : "The server did not answer. Look in the change log before trying this row again.";
            tally[row.state_label] = (tally[row.state_label] || 0) + 1;
          });
          todo.slice(at + batch.length).forEach(function (row) {
            row.state = "not_sent"; row.state_label = "Not sent"; row.message = "Not sent: the apply stopped before this row.";
            tally[row.state_label] = (tally[row.state_label] || 0) + 1;
          });
          finish("The apply stopped (" + message(xhr, true) + ").");
        });
      };
      next();
    });
  }

  /* ---- the date filter (partials/day_range.html): From and To only when they are chosen ---- */
  var showDates = function () {
    $(".sd-dates").each(function () {
      $(this).find("[name=from], [name=to]").parent().prop("hidden", $(this).find("[name=cycle]").val() !== "custom");
    });
  };
  $(".sd-dates").on("change", "[name=cycle]", showDates);

  /* ---- shifted houses: challans that still name the house the material left, one button each ---- */
  if ($("#sd-shifted-page").length) {
    var W = { rows: null, results: {}, gone: [], saving: "" };
    var W_FILTERS = { q: "#sd-shifted-q", show: "#sd-shifted-show", slum: "#sd-shifted-slum", cycle: "#sd-shifted-dates [name=cycle]" };
    var $wFrom = $("#sd-shifted-dates [name=from]"), $wTo = $("#sd-shifted-dates [name=to]");
    var inDates = function (day) {
      var cycle = $(W_FILTERS.cycle).val(), range = cycle === "custom" ? [$wFrom.val(), $wTo.val()] : config.ranges[cycle] || ["", ""];
      if (range[0] && range[1] && range[0] > range[1]) range = [range[1], range[0]];
      return !range[0] && !range[1] || !!day && (!range[0] || day >= range[0]) && (!range[1] || day <= range[1]);
    };
    var shiftKey = function (row) { return [row.slum_id, row.challan_uuid, row.phase, row.giver].join("|"); };
    var swapText = function (row) { return row.giver + " -> " + (row.receivers.join(", ") || "outside the slum"); };
    var shiftedShown = function () {
      var keys = window.SDMatch.searchKeys($("#sd-shifted-q").val()), show = $("#sd-shifted-show").val(), slum = $("#sd-shifted-slum").val();
      return W.gone.concat(W.rows).filter(function (row) {
        if (slum && String(row.slum_id) !== slum) return false;
        if (show && (show === "ready") !== !row.reason) return false;
        if (!inDates(row.day)) return false;
        // whole numbers only: 43 finds house 43 or 0043 or challan 43, never 143, 430 or 43A
        return !keys.length || [row.giver, row.challan].concat(row.receivers).some(function (number) { return number && window.SDMatch.matches(keys, number); });
      });
    };
    var shiftedRow = function (row) {
      var result = W.results[shiftKey(row)], saving = W.saving === row.stamp, last = "";
      if (result) last += '<div class="sd-shifted-result" tabindex="-1" data-line="' + esc(shiftKey(row)) + '"><span class="sd-status sd-status--' + esc(result.state) + '">' + esc(result.state_label) + "</span>" +
        (result.message ? '<div class="sd-muted">' + esc(result.message) + "</div>" : "") +
        (result.url ? ' <a href="' + esc(result.url) + '">See the change</a>' : "") + "</div>";
      if (row.reason) last += esc(row.reason) + (row.change_url ? ' <a href="' + esc(row.change_url) + '">See the earlier change</a>' : "");
      else if (!row.finished && config.can_save) last += '<button type="button" class="ph-btn ph-btn--sm ph-btn--primary sd-shifted-apply' + (saving ? " sd-busy" : "") + '" data-stamp="' + esc(row.stamp) + '"' +
        (W.saving ? " disabled" : "") + ">" + (saving ? "Saving…" : "Change " + esc(row.giver) + " to " + esc(row.receivers.join(" and "))) + "</button>";
      else if (!row.finished) last += '<span class="sd-muted">Can be changed by someone who may save from the desk.</span>';
      return "<tr>" + '<td data-label="Slum"><a href="' + esc(row.slum_url) + (row.challan_uuid ? "?open=" + encodeURIComponent(row.challan_uuid) : "") + '">' + esc(row.slum) + "</a></td>" +
        '<td data-label="Challan"><strong>' + esc(row.challan || (row.challan_uuid ? "(no number)" : "—")) + "</strong></td>" +
        '<td data-label="Delivered" class="sd-nowrap">' + esc(row.day_shown || "—") + '</td><td data-label="Phase" class="sd-nowrap">' + esc(row.phase) + "</td>" +
        '<td data-label="House"><span class="sd-swap"><span class="sd-old">' + esc(row.giver) + '</span> -&gt; <span class="sd-new">' + esc(row.receivers.join(", ") || "outside the slum") + "</span></span></td>" +
        '<td data-label="Shifted on" class="sd-nowrap">' + esc(row.shifted_on || "—") + "</td><td>" + last + "</td></tr>";
    };
    var shiftedRender = function () {
      if (!W.rows) return;
      var rows = shiftedShown(), keys = window.SDMatch.searchKeys($("#sd-shifted-q").val());
      var ready = W.rows.filter(function (row) { return !row.reason; }).length;
      $("#sd-shifted-counts").text(W.rows.length ? plural(W.rows.length, "line", "lines") + ": " + ready + " can be changed by button, " +
        (W.rows.length - ready === 1 ? "1 needs" : (W.rows.length - ready) + " need") + " a person to look." + (rows.length < W.rows.length ? " Shown with these filters: " + rows.length + "." : "") : "");
      $("#sd-shifted-rows").html(rows.map(shiftedRow).join("") || '<tr><td colspan="7" class="sd-muted">' + (!W.rows.length ?
        "No challan names a house whose material was shifted. New shifts appear after the nightly sync, or after Sync now on the slum's page." :
        keys.length ? "No line with house or challan " + esc(keys.join(", ")) + ($("#sd-shifted-show").val() || $("#sd-shifted-slum").val() || $(W_FILTERS.cycle).val() ? " with these filters." : ".") :
        "No line matches these filters.") + "</td></tr>");
    };
    var shiftedUrl = function () {
      var asked = new URLSearchParams();
      Object.keys(W_FILTERS).forEach(function (key) { var value = $(W_FILTERS[key]).val(); if (value) asked.set(key, value); });
      if (asked.get("cycle") === "custom") {
        if ($wFrom.val()) asked.set("from", $wFrom.val());
        if ($wTo.val()) asked.set("to", $wTo.val());
      }
      window.history.replaceState({}, "", window.location.pathname + (asked.toString() ? "?" + asked : ""));
      asked.set("format", "xlsx");
      $("#sd-shifted-excel").attr("href", "?" + asked);
    };
    var shiftedTake = function (data) {
      W.rows = data.rows;
      var slums = {}, chosen = W.slum === undefined ? $("#sd-shifted-slum").val() : W.slum;
      W.rows.concat(W.gone).forEach(function (row) { slums[row.slum_id] = row.slum; });
      $("#sd-shifted-slum").html('<option value="">All slums</option>' + Object.keys(slums).sort(function (a, b) { return slums[a].localeCompare(slums[b]); })
        .map(function (id) { return '<option value="' + esc(id) + '">' + esc(slums[id]) + "</option>"; }).join("")).val(slums[chosen] ? chosen : "");
      W.slum = undefined;
      $("#sd-shifted-asof").text("From the web app's copy of AVNI" + (data.nightly ? ", nightly sync of " + data.nightly : "") +
        (data.listed_on ? "; list made " + data.listed_on : "") + ". A challan is read from AVNI again before it is changed.");
      shiftedRender();
      shiftedUrl();
    };
    var shiftedLoad = function (request) {
      $("#sd-shifted-error").prop("hidden", true);
      return request.done(shiftedTake).fail(function (xhr) {
        if (!W.rows) $("#sd-shifted-rows").html('<tr><td colspan="7"><div class="sd-error">' + esc(message(xhr)) + ' <button type="button" class="sd-linkbtn sd-shifted-retry">Try again</button></div></td></tr>');
        else $("#sd-shifted-error").text(message(xhr)).prop("hidden", false);
      });
    };
    var shiftedFirst = function () { $("#sd-shifted-rows").html(skeletonRows(7, 6)); shiftedLoad(getJSON(urls.shifted_rows)); };
    (function () {
      var asked = new URLSearchParams(window.location.search);
      $("#sd-shifted-q").val(asked.get("q") || "");
      $("#sd-shifted-show").val(["ready", "person"].indexOf(asked.get("show")) < 0 ? "" : asked.get("show"));
      W.slum = asked.get("slum") || "";
    })();
    $(window).on("beforeunload", function (event) { if (W.saving) { event.preventDefault(); event.originalEvent.returnValue = ""; } });
    $("#sd-shifted-q, #sd-shifted-show, #sd-shifted-slum, #sd-shifted-dates [name]").on("input change", function () { shiftedRender(); shiftedUrl(); });
    $("#sd-shifted-clear").on("click", function () { $("#sd-shifted-q, #sd-shifted-show, #sd-shifted-slum, #sd-shifted-dates [name]").val(""); showDates(); shiftedRender(); shiftedUrl(); });
    $(document).on("click", ".sd-shifted-retry", shiftedFirst);
    $("#sd-shifted-check").on("click", function () {
      if (W.saving) return;
      var $button = busy($(this), "Checking…");
      W.results = {}; W.gone = [];
      shiftedLoad(postJSON(urls.shifted_check)).always(function () { idle($button, "Check again"); });
    });
    $(document).on("click", ".sd-shifted-apply", function () {
      var stamp = $(this).data("stamp"), row = (W.rows || []).filter(function (one) { return one.stamp === stamp; })[0];
      if (!row || W.saving) return;
      var both = row.receivers.length > 1, name = "challan " + (row.challan || "(no number)") + " of " + row.day_shown;
      if (!window.confirm((config.writes_enabled ? "" : "Dry run, nothing is sent to AVNI. ") + "Change " + name + " in " + row.slum + "?\n\n" + row.phase + ": house " + row.giver + " comes off, house" +
        (both ? "s " : " ") + row.receivers.join(" and ") + (both ? " take" : " takes") + " its place. A line about it is added to the challan's comment.")) return;
      W.saving = stamp; delete W.results[shiftKey(row)];
      $("#sd-shifted-check").prop("disabled", true);
      shiftedRender();
      var ended = function (result) {
        W.saving = "";
        $("#sd-shifted-check").prop("disabled", false);
        W.results[shiftKey(row)] = result;
        $("#sd-shifted-live").text(swapText(row) + ": " + result.state_label + ". " + (result.message || ""));
        shiftedLoad(getJSON(urls.shifted_rows)).always(function () {
          // a line that is done leaves the list: it stays on the page with its result until the page is left
          var still = W.rows.some(function (one) { return shiftKey(one) === shiftKey(row); });
          if (!still) W.gone.unshift($.extend({}, row, { finished: true }));
          shiftedRender();
          $(".sd-shifted-result").filter(function () { return this.getAttribute("data-line") === shiftKey(row); }).trigger("focus");
        });
      };
      postJSON(urls.shifted_apply, { stamp: stamp }).done(ended).fail(function (xhr) {
        ended(nothingSent(xhr) || (xhr.responseJSON && xhr.responseJSON.error) ? { state: "not_applied", state_label: "Not changed", message: message(xhr, true) } :
          { state: "unknown", state_label: "Outcome unknown", message: "The server did not answer. Look in the change log before trying again.", url: urls.changes });
      });
    });
    shiftedFirst();
  }

  var $page = $("#sd-slum");
  if (!$page.length) return;
  try { window.localStorage.setItem("sd-last-slum", JSON.stringify(config.slum)); } catch (e) { /* private mode */ }

  /* ---- slum page state --------------------------------------------------------------------- */
  var S = { rows: [], byUuid: {}, ticked: {}, cards: [], tab: "challans", loaded: {}, filters: { q: "", phase: "", flag: "", from: "", to: "" } };
  var FILTER_IDS = { q: "#sd-q", phase: "#sd-phase", flag: "#sd-flag", from: "#sd-from", to: "#sd-to" };
  var H = { rows: [], byUuid: {}, forms: {}, order: [], questions: [], byName: {}, phases: [], ticked: {}, shown: [], filters: { hq: "", hstatus: "", hphase: "", hflag: "" } };
  var HFILTER_IDS = { hq: "#sd-hq", hstatus: "#sd-hstatus", hphase: "#sd-hphase", hflag: "#sd-hflag" };
  var T = { mode: "", kind: "", row: null, entries: [], typed: {}, chosen: [], quick: { phase: 0, materials: {}, date: "", challan: "", bill: "", note: "" } };
  var FORM_TAGS = { tracking: "Tracking", daily: "Daily reporting", factsheet: "Factsheet" };
  function useForm(kind) {
    /* Point the editor at one of the household's forms: its questions, and its phases when it has a date per material. */
    var form = H.forms[kind] || { questions: [], phases: [] };
    T.kind = kind; H.questions = form.questions; H.phases = form.phases || []; H.byName = {};
    form.questions.forEach(function (q) { H.byName[q.name] = q; });
  }
  var SAVED = { verified: 1, unchanged: 1, dry_run: 1 };
  var REVIEW_MINUTES = (config.review_minutes || 30) - 3;       // a little before the server's own limit
  window.addEventListener("beforeunload", function (event) {
    if (S.saving) { event.preventDefault(); event.returnValue = ""; }       // a save in progress must not be cut off
  });

  function readUrl() {
    var asked = new URLSearchParams(window.location.search);
    S.tab = asked.get("tab") || "challans";
    Object.keys(S.filters).forEach(function (key) { S.filters[key] = asked.get(key) || ""; });
    Object.keys(H.filters).forEach(function (key) { H.filters[key] = asked.get(key) || ""; });
    // fixed lists: a value from an old link that is not among them is dropped, not applied out of sight
    if (S.filters.flag && ["flagged", "clean"].indexOf(S.filters.flag) < 0) S.filters.flag = "";
    if (H.filters.hphase && ["none", "Phase 1", "Phase 2", "Phase 3 (door)", "Septic tank"].indexOf(H.filters.hphase) < 0) H.filters.hphase = "";
    if (H.filters.hflag && ["notes", "nochallan"].indexOf(H.filters.hflag) < 0) H.filters.hflag = "";
    S.house = asked.get("house") || ""; S.form = asked.get("form") || "";
    return (asked.get("open") || "").split(",").filter(Boolean);
  }
  function writeUrl(open, push) {
    var asked = new URLSearchParams();
    if (S.tab !== "challans") asked.set("tab", S.tab);
    Object.keys(S.filters).forEach(function (key) { if (S.filters[key]) asked.set(key, S.filters[key]); });
    if (open && open.length) asked.set("open", open.join(","));
    Object.keys(H.filters).forEach(function (key) { if (H.filters[key]) asked.set(key, H.filters[key]); });
    if (T.mode === "one" && T.row) { asked.set("house", T.row.uuid); asked.set("form", T.kind); }
    var text = asked.toString();
    window.history[push ? "pushState" : "replaceState"]({}, "", window.location.pathname + (text ? "?" + text : ""));
  }
  function openUuids() { return S.cards.map(function (card) { return card.uuid; }); }

  /* ---- tabs ------------------------------------------------------------------------------------ */
  var HINTS = {
    challans: "Click a challan to correct it. Tick several to correct them together.",
    households: "Click a house to correct its toilet tracking, daily reporting or family factsheet. Tick several to correct the same questions for all of them in a grid. Under each phase date you see the challan that lists the house for that phase, or “not on any challan”. Toilet tracking is the new form that is replacing daily reporting; a house can have either or both.",
    changes: "Every change made to this slum from the desk, newest first.",
    notes: "Notes the team has left about households in this slum.",
  };
  function setStep(panel, step) {
    $(panel).find(".sd-steps li").each(function (index) { $(this).toggleClass("is-done", index < step).toggleClass("is-now", index === step); });
  }
  function showTab(tab) {
    S.tab = $(".sd-tab[data-tab='" + tab + "']").length ? tab : "challans";
    $("#sd-hint").text(HINTS[S.tab] || "");
    $(".sd-tab").each(function () { $(this).toggleClass("is-on", $(this).data("tab") === S.tab).attr("aria-selected", $(this).data("tab") === S.tab); });
    $(".sd-pane").each(function () { this.hidden = $(this).data("pane") !== S.tab; });
    if (S.tab === "households" && !S.loaded.households) loadHouseholds();
    if (S.tab === "changes" && !S.loaded.changes) loadChanges();
    if (S.tab === "notes" && !S.loaded.notes) loadNotes();
  }
  $(".sd-tab").on("click", function () { showTab($(this).data("tab")); writeUrl(openUuids(), false); });

  /* ---- challan list ---------------------------------------------------------------------------- */
  function loadChallans() {
    S.challans = "loading";
    $("#sd-challan-rows").html(skeletonRows(8, 6));
    return getJSON(urls.challans).done(function (data) {
      S.challans = "ok"; S.hasLocation = data.has_location !== false;
      $(".sd-syncnow").prop("hidden", !S.hasLocation);
      S.rows = data.rows;
      S.byUuid = {};
      data.rows.forEach(function (row) { S.byUuid[row.uuid] = row; });
      S.missing = data.missing || []; S.missingTotal = data.missing_total || S.missing.length;
      $("#sd-count-challans").text(data.rows.length);
      showSync(data.sync);
      $("#sd-copy-synced").text(data.copy_synced || "not synced yet");
      $("#sd-rule-notice").text(data.rule_notice || "").prop("hidden", !data.rule_notice);
      var phases = {};
      data.rows.forEach(function (row) { if (row.phase) phases[row.phase] = 1; });
      $("#sd-phase").html('<option value="">All phases</option>' + config.phases.filter(function (p) { return phases[p]; })
        .map(function (p) { return '<option value="' + esc(p) + '">' + esc(p) + "</option>"; }).join(""));
      // a filter from an old link that this list cannot show is dropped, not applied out of sight
      if (S.filters.phase && !phases[S.filters.phase]) { S.filters.phase = ""; writeUrl(openUuids(), false); }
      $("#sd-phase").val(S.filters.phase);
      renderChallans();
      renderMissing();
      if (S.loaded.households) renderHouseholds();
    }).fail(function (xhr) {
      S.challans = "failed";
      $("#sd-challan-rows").html('<tr><td colspan="8"><div class="sd-error">' + esc(message(xhr)) +
        ' <button type="button" class="sd-linkbtn sd-retry-challans">Try again</button></div></td></tr>');
      if (S.loaded.households) renderHouseholds();
    });
  }

  $(document).on("click", ".sd-retry-challans", function () { loadChallans(); });
  function shownRows() {
    var f = S.filters, keys = window.SDMatch.searchKeys(f.q);
    return S.rows.filter(function (row) {
      if (f.phase && row.phase !== f.phase) return false;
      if (f.flag === "flagged" && !row.flags.length) return false;
      if (f.flag === "clean" && row.flags.length) return false;
      if (f.from && (!row.day || row.day < f.from)) return false;
      if (f.to && (!row.day || row.day > f.to)) return false;
      // whole numbers only: 42 finds challan 42 or house 0042, never 142 or 420
      if (!keys.length || window.SDMatch.matches(keys, row.number)) return true;
      return row.households.some(function (h) { return h.known && window.SDMatch.matches(keys, h.number); });
    });
  }

  function renderChallans() {
    var rows = shownRows();
    var html = rows.map(function (row) {
      var named = row.households.filter(function (h) { return h.known; });
      var voided = row.households.filter(function (h) { return !h.known && h.reason === "voided in AVNI"; });
      var unnamed = row.households.length - named.length - voided.length;
      var houses = [named.slice(0, 8).map(function (h) { return esc(h.number); }).join(", ") + (named.length > 8 ? " …" : ""),
        voided.length ? voided.map(function (h) { return esc(h.number); }).join(", ") + " voided in AVNI" : "",
        unnamed ? unnamed + " not in the web app's copy yet" : ""].filter(Boolean).join(" + ");
      return '<tr class="sd-click' + (S.ticked[row.uuid] ? " is-ticked" : "") + '" data-uuid="' + esc(row.uuid) + '">' +
        '<td class="sd-tick"><input type="checkbox" class="sd-tick-one" aria-label="Tick challan ' + esc(row.number) + '"' + (S.ticked[row.uuid] ? " checked" : "") + "></td>" +
        "<td><strong>" + esc(row.number || "(no number)") + "</strong>" + alsoFor(row) + "</td>" +
        '<td><span class="vf-record" data-vf-record="' + esc(row.uuid) + '"></span></td>' +
        "<td class=\"sd-nowrap\" data-label=\"Delivered\">" + esc(row.day_shown) + "</td><td class=\"sd-nowrap\" data-label=\"Phase\">" + esc(row.phase) + "</td>" +
        "<td data-label=\"Materials\">" + (row.materials.length ? esc(row.materials.join(", ")) : '<span class="sd-muted">—</span>') + "</td>" +
        "<td data-label=\"Houses\"><strong>" + row.households.length + '</strong> <span class="sd-muted">' + houses + "</span></td>" +
        "<td>" + row.flags.map(function (flag) { return '<span class="sd-flag">' + esc(flag) + "</span>"; }).join("") +
          (row.attention || []).slice(0, 3).map(function (a) { return '<div class="sd-why"><strong>' + esc(a.number) + "</strong> " + esc(a.reason) + "</div>"; }).join("") +
          ((row.attention || []).length > 3 ? '<div class="sd-why">and ' + (row.attention.length - 3) + " more, shown when you open the challan</div>" : "") + "</td>" +
        "<td class=\"sd-nowrap\" data-label=\"Last changed\">" + esc(row.modified_shown) + '<div class="sd-muted">' + esc(row.modified_by) + "</div></td></tr>";
    }).join("");
    $("#sd-challan-rows").html(html || '<tr><td colspan="9" class="sd-muted">' +
      (S.rows.length ? (window.SDMatch.searchKeys(S.filters.q).length ? "No challan or house numbered " + esc(window.SDMatch.searchKeys(S.filters.q).join(", ")) + " in this slum" +
        (S.filters.phase || S.filters.flag || S.filters.from || S.filters.to ? " with these filters" : "") + "." : "No challan matches these filters.") :
        !S.hasLocation ? "This slum has no AVNI location linked in the web app, so its challans cannot be listed or synced." :
        "No challan of this slum is in the web app's copy. If one was entered today, press Sync now.") + "</td></tr>");
    var shown = rows.map(function (row) { return row.uuid; });
    $("#sd-tick-all").prop("checked", shown.length > 0 && shown.every(function (uuid) { return S.ticked[uuid]; }));
    var count = Object.keys(S.ticked).length;
    $("#sd-edit-ticked").prop("disabled", !count).text("Edit ticked (" + count + ")");
  }

  Object.keys(FILTER_IDS).forEach(function (key) {
    $(FILTER_IDS[key]).on("input change", function () {
      if (S.filters[key] === $(this).val()) return;      // leaving the box must not redraw the row being tapped
      S.filters[key] = $(this).val(); showCycle(); renderChallans(); writeUrl(openUuids(), false); });
  });
  function showCycle() {      // the cycle or year whose days From and To hold
    var from = S.filters.from, to = S.filters.to;
    $("#sd-cycle").val(!from && !to ? "" : Object.keys(config.ranges).filter(function (key) {
      return config.ranges[key][0] === from && config.ranges[key][1] === to; })[0] || "custom");
  }
  $("#sd-cycle").on("change", function () {
    if (this.value === "custom") { $("#sd-from").trigger("focus"); return; }
    var range = config.ranges[this.value] || ["", ""];
    S.filters.from = range[0]; S.filters.to = range[1];
    $("#sd-from").val(range[0]); $("#sd-to").val(range[1]);
    renderChallans(); writeUrl(openUuids(), false);
  });
  $("#sd-clear").on("click", function () {
    Object.keys(FILTER_IDS).forEach(function (key) { S.filters[key] = ""; $(FILTER_IDS[key]).val(""); });
    showCycle();
    renderChallans(); writeUrl(openUuids(), false);
  });
  $(".sd-more-toggle").on("click", function () {
    var $more = $("#" + $(this).data("target")), open = $more.prop("hidden");
    $more.prop("hidden", !open);
    $(this).attr("aria-expanded", open).text(open ? "Fewer filters" : "More filters");
  });
  function openMoreIfUsed() {
    if (S.filters.phase || S.filters.from || S.filters.to) $(".sd-more-toggle[data-target='sd-more-challans']").trigger("click");
    if (H.filters.hstatus || H.filters.hphase) $(".sd-more-toggle[data-target='sd-more-households']").trigger("click");
  }
  /* ---- the copy: when it was synced, and "Sync now" --------------------------------------------- */
  function showSync(info) {
    if (!info) return;
    $(".sd-syncinfo").text(info.slum ? "This slum was synced from AVNI on " + info.slum + "." + (info.nightly ? " Last nightly sync started " + info.nightly + "." : "") :
      info.nightly ? "Last nightly sync from AVNI started " + info.nightly + "." : "Not synced from AVNI yet.");
  }
  function syncSlum() {
    var failed = [];
    if (S.syncing) return;
    S.syncing = true;
    busy($(".sd-syncnow"), "Syncing…");
    $("#sd-challans, #sd-households").addClass("is-refreshing");
    $(".sd-syncinfo").text("Reading challans from AVNI (1 of 5)…");
    var finish = function (text) {
      S.loaded = {};
      loadChallans().always(function () {
        if (S.tab === "households") loadHouseholds(); else if (S.tab !== "challans") showTab(S.tab);
        idle($(".sd-syncnow"), "Sync now from AVNI"); S.syncing = false;
        $("#sd-challans, #sd-households").removeClass("is-refreshing");
        if (text) $(".sd-syncinfo").text(text);
      });
    };
    var step = function (key) {
      postJSON(urls.sync, { step: key }).done(function (data) {
        failed = failed.concat(data.failed_records || []);
        if (data.next) { $(".sd-syncinfo").text("Reading " + data.next_label + " from AVNI (" + (data.position + 1) + " of " + data.steps + ")…"); step(data.next); }
        else finish(failed.length ? "Synced, except " + plural(failed.length, "record", "records") + " not taken into the web app's copy: " +
          failed.slice(0, 8).join("; ") + (failed.length > 8 ? "; and " + (failed.length - 8) + " more" : "") + "." : "");
      }).fail(function (xhr) { finish("The sync stopped: " + message(xhr, true) + " What was read before that is kept."); });
    };
    step("");
  }
  $(document).on("click", ".sd-syncnow", syncSlum);

  /* "Get latest from AVNI" on an open record: read it again, and bring the list's copy of it up to date. */
  function getLatest(kind, uuid) {
    return postJSON(urls.latest.replace("KIND", encodeURIComponent(kind)).replace("UUID", encodeURIComponent(uuid)), {});
  }
  function latestButton(cls, uuid, readAt, reading) {
    return '<span class="sd-latest">' + (readAt ? "Read from AVNI " + esc(readAt) + ". " : "") + '<button type="button" class="sd-linkbtn ' + cls + '" data-uuid="' + esc(uuid) + '"' +
      (reading ? ' disabled aria-busy="true"' : "") + ">" + (reading ? '<span class="sd-busy"></span>Reading AVNI…' : "Get latest from AVNI") + "</button></span>";
  }
  $("#sd-challan-rows").on("click", "tr.sd-click", function (event) {
    var uuid = $(this).data("uuid");
    if ($(event.target).closest(".vf-record").length) return;      // photos and Check belong to data verification
    if ($(event.target).is("input")) {
      if (event.target.checked) S.ticked[uuid] = 1; else delete S.ticked[uuid];
      renderChallans();
      return;
    }
    openEditor([uuid], true);
  });
  $("#sd-tick-all").on("change", function () {
    var on = this.checked;
    shownRows().forEach(function (row) { if (on) S.ticked[row.uuid] = 1; else delete S.ticked[row.uuid]; });
    renderChallans();
  });
  $("#sd-edit-ticked").on("click", function () {
    var uuids = Object.keys(S.ticked);
    if (uuids.length > config.inline_limit) {
      window.alert("At most " + config.inline_limit + " challans can be edited together. Untick some.");
      return;
    }
    openEditor(uuids, true);
  });

  function renderMissing() {
    var rows = S.missing;
    $("#sd-missing-card").prop("hidden", !rows.length);
    $("#sd-missing").html(rows.slice(0, 60).map(function (row) {
      var fits = row.fits.map(function (fit) {
        return '<button type="button" class="ph-btn ph-btn--sm sd-add-to" data-challan="' + esc(fit.uuid) + '" data-uuid="' + esc(row.uuid) +
          '" data-number="' + esc(row.number) + '">Add to challan ' + esc(fit.number) + " (" + esc(fit.day_shown) + ")</button>";
      }).join(" ");
      return '<div class="sd-missing-row"><strong>' + esc(row.number) + "</strong><span>" + esc(row.phase) + " · " + esc(row.day_shown) +
        '</span><span class="sd-muted">' + esc(row.summary) + "</span><span>" + (fits || '<span class="sd-muted">no challan fits</span>') + "</span></div>";
    }).join("") + (S.missingTotal > 60 ? '<p class="ac-note">' + (S.missingTotal - 60) + " more not shown.</p>" : ""));
  }
  $("#sd-missing").on("click", ".sd-add-to", function () {
    var $b = $(this), prefill = {};
    prefill[$b.data("challan")] = [{ uuid: String($b.data("uuid")), number: String($b.data("number")) }];
    openEditor([String($b.data("challan"))], true, prefill);
  });

  /* ---- editor ---------------------------------------------------------------------------------- */
  function draftKey(uuid) { return "sd-draft-" + config.slum.id + "-" + uuid; }
  function saveDraft(card) {
    try {
      if (isDirty(card)) window.sessionStorage.setItem(draftKey(card.uuid), JSON.stringify({ base: card.data.modified, at: nowText(), w: card.w }));
      else window.sessionStorage.removeItem(draftKey(card.uuid));
    } catch (e) { /* storage full or blocked: the edit simply is not kept across reloads */ }
  }
  function dropDraft(uuid) { try { window.sessionStorage.removeItem(draftKey(uuid)); } catch (e) { /* ignore */ } }

  function freshWanted(data) {
    return { number: data.number, date: data.day || "", phase: data.phase, materials: data.materials.slice(), add: [], remove: {}, voided: false };
  }
  function sameSet(a, b) { return a.length === b.length && a.slice().sort().join("|") === b.slice().sort().join("|"); }
  function wantedOf(card) {
    var d = card.data, w = card.w, wanted = {};
    if (w.voided) return { void: true };       // a void goes alone; other edits typed here are not sent with it
    if (w.number.trim() !== d.number) wanted.number = w.number;
    if (w.date !== (d.day || "")) wanted.date = w.date;
    if (w.phase !== d.phase) wanted.phase = w.phase;
    if (w.phase !== d.phase || !sameSet(w.materials, d.materials)) { if (config.materials[w.phase]) wanted.materials = w.materials.slice(); }
    if (w.add.length) wanted.add = w.add.map(function (h) { return h.uuid; });
    var removed = Object.keys(w.remove);
    if (removed.length) wanted.remove = removed;
    return wanted;
  }
  function isDirty(card) { return !!card.data && !card.saved && Object.keys(wantedOf(card)).length > 0; }
  function dirtyCards() { return S.cards.filter(isDirty); }

  function openEditor(uuids, push, prefill) {
    if (!S.cards.length) S.returnFocus = document.activeElement;
    S.cards = uuids.map(function (uuid) { return { uuid: uuid, data: null, error: "" }; });
    S.editorPushed = !!push;
    $("#sd-editor").prop("hidden", false);
    setStep("#sd-editor", 0);
    $("#sd-editor-title").text(uuids.length === 1 ? "Challan" : plural(uuids.length, "challan", "challans") + " edited together");
    if (push) writeUrl(uuids, true);
    renderEditor();
    $("#sd-editor-title").attr("tabindex", "-1").trigger("focus");
    // one after the other: each card is several AVNI reads, and the desk's budget is shared
    var cards = S.cards.slice(), next = function (index) {
      if (index >= cards.length || S.cards !== cards && S.cards.indexOf(cards[index]) < 0) return;
      loadCard(cards[index], prefill && prefill[cards[index].uuid]).always(function () { next(index + 1); });
    };
    next(0);
  }
  function closeEditor(fromHistory) {
    if (S.saving) return;
    S.cards = []; S.reviewing = false; unlock();
    $("#sd-editor, #sd-review-panel").prop("hidden", true);
    if (!fromHistory) {
      // Close takes the history step back that opening took, so Back does not open the editor again
      if (S.editorPushed) { S.editorPushed = false; window.history.back(); } else writeUrl([], false);
    }
    if (S.returnFocus && document.body.contains(S.returnFocus)) S.returnFocus.focus();
  }

  function loadCard(card, prefill) {
    card.error = "";
    return getJSON(urls.challan.replace("UUID", encodeURIComponent(card.uuid))).done(function (data) {
      card.data = data.challan;
      card.candidates = data.candidates;
      card.busy = data.busy;
      card.history = data.history || [];
      card.copySynced = data.copy_synced;
      card.readAt = data.read_at; card.reading = false;
      card.w = freshWanted(card.data);
      card.restored = "";
      try {
        var draft = JSON.parse(window.sessionStorage.getItem(draftKey(card.uuid)) || "null");
        if (draft && draft.base === card.data.modified) { card.w = draft.w; card.restored = "Your unsaved changes from " + draft.at + " were restored."; card.pasteText = draft.paste || ""; }
        else if (draft) { dropDraft(card.uuid); card.restored = "Your unsaved changes were dropped because this challan was changed in AVNI since."; }
      } catch (e) { /* unreadable draft: start clean */ }
      (prefill || []).forEach(function (h) { addHousehold(card, h); });
      loadCardNotes(card);
      renderEditor();
    }).fail(function (xhr) { card.error = message(xhr); renderEditor(); });
  }
  $(document).on("click", ".sd-card-latest", function () {
    var uuid = String($(this).data("uuid")), card = S.cards.filter(function (c) { return c.uuid === uuid; })[0];
    if (!card || card.reading) return;
    card.reading = true; renderEditor();
    getLatest("challan", uuid).done(function () { loadCard(card); loadChallans(); })
      .fail(function (xhr) {
        card.reading = false; card.restored = message(xhr);
        if (xhr.status === 409) { loadChallans(); }      // it moved to another slum: the list drops it
        renderEditor();
      });
  });
  function loadCardNotes(card) {
    var ids = card.data.households.map(function (h) { return h.uuid; }).concat(card.w.add.map(function (h) { return h.uuid; }));
    if (!ids.length) return;
    getJSON(urls.notes, { household: ids.join(","), status: "open" }).done(function (data) { card.notes = data.notes; renderEditor(); });
  }
  function addHousehold(card, household) {
    /* "kept" (it was being taken off), "added", or "already" (on the challan, or added already) */
    if (card.w.remove[household.uuid]) { delete card.w.remove[household.uuid]; return "kept"; }
    var known = card.data.households.concat(card.w.add).some(function (h) { return h.uuid === household.uuid; });
    if (known) return "already";
    card.w.add.push({ uuid: household.uuid, number: household.number });
    return "added";
  }

  function choice(name, value, on, type, index) {
    return '<label class="sd-choice' + (on ? " is-on" : "") + '"><input type="' + type + '" name="' + name + "-" + index + '" value="' + esc(value) +
      '" data-field="' + name + '"' + (on ? " checked" : "") + "> " + esc(value) + "</label>";
  }
  function pickList(title, rows, added, kind) {
    var body = rows.map(function (row) {
      var on = added[row.uuid];
      return '<label><input type="checkbox" class="sd-candidate" data-uuid="' + esc(row.uuid) + '" data-number="' + esc(row.number) + '"' + (on ? " checked" : "") +
        "><strong>" + esc(row.number) + "</strong><span>" + (row.reason ? '<span class="sd-reason">' + esc(row.reason) + "</span><br>" : "") +
        '<span class="sd-muted">' + esc(row.summary) + "</span></span></label>";
    }).join("");
    return '<div class="sd-pick"><div class="sd-pick-head"><span>' + esc(title) + " (" + rows.length + ")</span></div>" +
      (body || '<div class="sd-pick-empty">' + (kind === "fits" ? "No household fits this challan as it is typed here." : "None.") + "</div>") + "</div>";
  }

  function cardHtml(card, index) {
    if (card.error) return '<div class="sd-card"><div class="sd-error">' + esc(card.error) +
      ' <button type="button" class="sd-linkbtn sd-card-retry" data-uuid="' + esc(card.uuid) + '">Try again</button></div></div>';
    if (!card.data) return skeletonCard(4);
    var d = card.data, w = card.w, added = {};
    w.add.forEach(function (h) { added[h.uuid] = 1; });
    var was = function (changed, old) { return changed ? '<span class="sd-was">was ' + esc(old || "empty") + "</span>" : ""; };
    var materials = config.materials[w.phase];
    var chips = d.households.map(function (h) {
      var gone = w.remove[h.uuid];
      return '<span class="sd-chip' + (gone ? " is-gone" : "") + (h.known ? "" : " is-unknown") + (h.reason ? " is-warn" : "") + '"' +
        (h.reason ? ' title="' + esc(h.reason) + '"' : "") + ">" + (h.reason ? "⚠ " : "") + esc(h.number) +
        (!h.known && h.reason ? ' <span class="sd-chip-why">' + esc(h.reason) + "</span>" : "") +
        '<button type="button" class="sd-chip-toggle" data-uuid="' + esc(h.uuid) + '" aria-label="' + (gone ? "Keep house " : "Take house ") + esc(h.number) +
        (gone ? " on this challan" : " off this challan") + '">' + (gone ? "keep" : "remove") + "</button></span>";
    }).concat(w.add.map(function (h) {
      return '<span class="sd-chip is-new">+ ' + esc(h.number) + '<button type="button" class="sd-chip-drop" data-uuid="' + esc(h.uuid) +
        '" aria-label="Do not add house ' + esc(h.number) + '">undo</button></span>';
    })).join("");
    var candidates = card.candidates || { fits: [], attention: [], ready: false };
    var notes = (card.notes || []).map(function (n) { return "<li><strong>" + esc(n.household_number) + "</strong>: " + esc(n.text) + ' <span class="sd-muted">' + esc(n.author) + ", " + esc(n.when) + "</span></li>"; }).join("");
    var history = (card.history || []).map(function (h) { return '<li><a href="' + esc(h.url) + '">' + esc(h.when) + "</a> " + esc(h.who) + ": " + esc(h.reason) + ' <span class="sd-muted">' + esc(h.result) + "</span></li>"; }).join("");
    return '<div class="sd-card" data-card="' + index + '">' +
      '<div class="sd-card-head"><h3>Challan ' + esc(d.number || "(no number)") + '</h3><span class="sd-muted">' + esc(d.phase || "no phase") +
      ((d.also_for || []).length ? " · also entered for " + esc(d.also_for.join(", ")) : "") +
      (d.day_shown ? " · delivered " + esc(d.day_shown) : " · no delivery date") +
      " · last changed in AVNI " + esc(d.modified_shown) + " " + esc(d.modified_by) + " · " + plural(d.photos, "photo", "photos") + " (view only)</span>" + latestButton("sd-card-latest", card.uuid, card.readAt, card.reading) + "</div>" +
      '<div class="vf-record vf-record--big" data-vf-record="' + esc(card.uuid) + '"></div>' +
      (card.busy ? '<div class="sd-error">' + esc(card.busy) + " is saving this challan right now.</div>" : "") +
      (card.restored ? '<div class="ac-result ac-result--warn">' + esc(card.restored) + "</div>" : "") +
      d.flags.map(function (flag) { return '<span class="sd-flag">' + esc(flag) + "</span>"; }).join("") +
      '<div class="sd-form">' +
      '<label for="sd-number-' + index + '">Challan number</label><div><input class="ph-input" id="sd-number-' + index + '" data-field="number" maxlength="50" value="' + esc(w.number) + '">' +
        '<span class="sd-was-slot" data-for="number">' + was(w.number.trim() !== d.number, d.number) + "</span></div>" +
      '<label for="sd-date-' + index + '">Delivery date</label><div><input type="date" class="ph-input" id="sd-date-' + index + '" data-field="date" max="' + today() + '" value="' + esc(w.date) + '">' +
        '<span class="sd-dayshown">' + esc(dayText(w.date)) + "</span>" + was(w.date !== (d.day || ""), d.day_shown) + "</div>" +
      '<span class="sd-label">Phase</span><div class="sd-choices">' + config.phases.map(function (p) { return choice("phase", p, w.phase === p, "radio", index); }).join("") + was(w.phase !== d.phase, d.phase) + "</div>" +
      '<span class="sd-label">Materials</span><div class="sd-choices">' + (materials ? materials.map(function (m) { return choice("material", m, w.materials.indexOf(m) >= 0, "checkbox", index); }).join("") +
        was(w.phase === d.phase && !sameSet(w.materials, d.materials), d.materials.join(", ")) : '<span class="sd-muted">This phase has no material list.</span>') + "</div>" +
      "</div>" +
      '<div class="sd-section">Households on this challan (' + (d.households.length - Object.keys(w.remove).length + w.add.length) + ")</div>" +
      '<div class="sd-chips">' + (chips || '<span class="sd-muted">None.</span>') + "</div>" +
      ((d.attention || []).length ? '<div class="sd-attention"><div class="sd-attention-title">' + esc(plural(d.attention.length, "household on this challan needs", "households on this challan need")) +
        " attention</div>" + d.attention.map(function (a) {
          return '<div class="sd-attention-row"><strong>' + esc(a.number) + "</strong><span>" + esc(a.reason) + "</span></div>";
        }).join("") + '<p class="ac-note">This is what the AVNI form would say about them today, judged from the web app\'s copy' +
        (card.copySynced ? " (synced " + esc(card.copySynced) + ")" : " (not synced yet)") + ". Correct the household's tracking entry on the Households tab, or take it off this challan.</p></div>" : "") +
      '<div class="sd-section">Add households</div>' +
      '<div class="sd-paste"><input class="ph-input sd-grow" id="sd-paste-' + index + '" data-field="paste" value="' + esc(card.pasteText || "") +
        '" aria-label="House numbers to add to this challan" placeholder="Type or paste house numbers: 0583, 0584, 12A"><button type="button" class="ph-btn sd-paste-go">Add these</button></div>' +
      (card.pasteNote ? '<div class="ac-result ac-result--warn">' + esc(card.pasteNote) + "</div>" : "") +
      (card.candError ? '<div class="sd-error">The suggestions could not be refreshed: ' + esc(card.candError) + "</div>" : "") +
      (candidates.ready === false ? '<p class="ac-note">Choose the phase' + (materials ? ", the materials" : "") + " and the date to see which households fit.</p>" :
        '<div class="sd-two">' + pickList("Fits this challan", candidates.fits, added, "fits") + pickList("Needs attention", candidates.attention, added, "attention") + "</div>" +
        '<p class="ac-note">From the web app\'s copy of AVNI' + (card.copySynced ? ", synced " + esc(card.copySynced) : ", not synced yet") + ". The households you add are read from AVNI again before the review.</p>") +
      (notes ? '<div class="sd-section">Open notes for these households</div><ul class="sd-warnings">' + notes + "</ul>" : "") +
      (history ? '<div class="sd-section">Earlier desk changes to this challan</div><ul class="sd-warnings">' + history + "</ul>" : "") +
      (w.voided ? '<div class="sd-error">This challan will be voided: it disappears from the app and the mastersheet. Nothing else typed here is sent. ' +
        '<button type="button" class="sd-linkbtn sd-void" data-on="0">Do not void</button></div>' :
        config.can_save ? '<p class="sd-voidline"><button type="button" class="sd-linkbtn sd-void" data-on="1">Void this challan (entered twice or by mistake)</button></p>' : "") +
      "</div>";
  }

  function renderEditor() {
    var focused = document.activeElement, id = focused && focused.id, position = focused && focused.selectionStart;
    $("#sd-editor-body").html(S.cards.map(cardHtml).join(""));
    if (id) { var again = document.getElementById(id); if (again) { again.focus(); try { again.setSelectionRange(position, position); } catch (e) { /* not a text input */ } } }
    readOnly("#sd-editor-body");
    renderSummary();
  }
  /* Someone who can read but not save sees the values, not inputs that could never be saved. */
  function readOnly(scope) {
    if (config.can_save) return;
    $(scope).find("input, select, textarea, button").not(".sd-card-latest, .sd-track-latest, .sd-card-retry, .sd-formtab, .sd-entry-pick, #sd-entry-note, #sd-entry-note-add")
      .prop("disabled", true);
  }
  /* While a review is open, the edits under it are locked: what is reviewed is what gets saved. */
  function lock() { S.reviewing = true; $("#sd-editor-body, #sd-track-body").addClass("is-locked").attr("inert", ""); }
  function unlock() { S.reviewing = false; $("#sd-editor-body, #sd-track-body").removeClass("is-locked").removeAttr("inert"); }
  function backToEditing() {
    if (S.saving) return;
    $("#sd-review-panel").prop("hidden", true); S.resultShown = false; unlock();
    setStep("#sd-editor", 0); setStep("#sd-track", 0);
    renderSummary(); trackSummary();
    var title = !$("#sd-track").prop("hidden") ? "#sd-track-title" : "#sd-editor-title";
    $(title).attr("tabindex", "-1").trigger("focus");
  }
  function renderSummary() {
    var parts = [];
    dirtyCards().forEach(function (card) {
      var w = wantedOf(card), bits = [];
      (card.w.add || []).forEach(function (h) { bits.push('<span class="sd-plus">+ ' + esc(h.number) + "</span>"); });
      Object.keys(card.w.remove).forEach(function (uuid) {
        var h = card.data.households.filter(function (x) { return x.uuid === uuid; })[0];
        bits.push('<span class="sd-minus">− ' + esc(h ? h.number : uuid) + "</span>");
      });
      ["number", "date", "phase", "materials"].forEach(function (key) { if (w[key] !== undefined) bits.push(key); });
      if (w.void) bits = ['<span class="sd-minus">void this challan</span>'];
      parts.push("<strong>" + esc(card.data.number || "challan") + ":</strong> " + bits.join(", "));
    });
    $("#sd-editor-summary").html(parts.length ? parts.join(" &nbsp;·&nbsp; ") : "No changes yet.");
    if (S.reviewing) return;       // the review keeps its own state until it is closed
    $("#sd-review").removeClass("sd-busy").prop("disabled", !parts.length || !config.can_save).text(config.can_save ? "Review changes" : "You can read, not save");
    $("#sd-discard").prop("disabled", !parts.length);
  }

  function refreshCandidates(card) {
    /* one timer per card; only the latest answer counts, so a slow earlier one never overwrites it */
    window.clearTimeout(card.candTimer);
    card.candTimer = window.setTimeout(function () {
      var params = { phase: card.w.phase, date: card.w.date }, asked = (card.candSeq = (card.candSeq || 0) + 1);
      if (config.materials[card.w.phase]) params.materials = card.w.materials.join("|");
      getJSON(urls.candidates.replace("UUID", encodeURIComponent(card.uuid)), params)
        .done(function (data) { if (asked !== card.candSeq) return; card.candidates = data; card.candError = ""; renderEditor(); })
        .fail(function (xhr) { if (asked !== card.candSeq) return; card.candError = message(xhr, true) + " The lists below are for what was typed before."; renderEditor(); });
    }, 400);
  }
  function cardOf(element) { return S.cards[Number($(element).closest("[data-card]").data("card"))]; }

  $("#sd-editor-body").on("input", "[data-field='number']", function () {
      // updated in place, not by re-drawing the card: a re-draw between press and release would swallow the next click
      var card = cardOf(this); card.w.number = this.value; saveDraft(card); renderSummary();
      $(this).siblings(".sd-was-slot").html(card.w.number.trim() !== card.data.number ? '<span class="sd-was">was ' + esc(card.data.number || "empty") + "</span>" : "");
    })
    .on("input", "[data-field='paste']", function () { var card = cardOf(this); card.pasteText = this.value; })
    .on("change", "[data-field='date']", function () { var card = cardOf(this); card.w.date = this.value; saveDraft(card); renderEditor(); refreshCandidates(card); })
    .on("change", "[data-field='phase']", function () {
      var card = cardOf(this);
      card.w.phase = this.value;
      card.w.materials = this.value === card.data.phase ? card.data.materials.slice() : [];
      saveDraft(card); renderEditor(); refreshCandidates(card);
    })
    .on("change", "[data-field='material']", function () {
      var card = cardOf(this), at = card.w.materials.indexOf(this.value);
      if (this.checked && at < 0) card.w.materials.push(this.value);
      if (!this.checked && at >= 0) card.w.materials.splice(at, 1);
      saveDraft(card); renderEditor(); refreshCandidates(card);
    })
    .on("click", ".sd-chip-toggle", function () {
      var card = cardOf(this), uuid = String($(this).data("uuid"));
      if (card.w.remove[uuid]) delete card.w.remove[uuid]; else card.w.remove[uuid] = 1;
      saveDraft(card); renderEditor();
    })
    .on("click", ".sd-chip-drop", function () {
      var card = cardOf(this), uuid = String($(this).data("uuid"));
      card.w.add = card.w.add.filter(function (h) { return h.uuid !== uuid; });
      saveDraft(card); renderEditor();
    })
    .on("change", ".sd-candidate", function () {
      var card = cardOf(this), uuid = String($(this).data("uuid"));
      if (this.checked) addHousehold(card, { uuid: uuid, number: String($(this).data("number")) });
      else card.w.add = card.w.add.filter(function (h) { return h.uuid !== uuid; });
      saveDraft(card); renderEditor();
    })
    .on("click", ".sd-void", function () { var card = cardOf(this); card.w.voided = String($(this).data("on")) === "1"; saveDraft(card); renderEditor(); })
    .on("keydown", "[data-field='paste']", function (event) { if (event.key === "Enter") { event.preventDefault(); $(this).siblings(".sd-paste-go").trigger("click"); } })
    .on("click", ".sd-paste-go", function () {
      var card = cardOf(this), text = $(this).siblings("[data-field='paste']").val();
      if (!String(text).trim() || card.resolving) return;
      card.resolving = true; busy($(this), "Finding…");
      postJSON(urls.resolve, { text: text }).always(function () { card.resolving = false; }).done(function (data) {
        var added = [], already = [];
        data.found.forEach(function (h) { (addHousehold(card, h) === "already" ? already : added).push(h.number); });
        var notes = [];
        if (added.length) notes.push("Added " + added.join(", ") + ".");
        if (already.length) notes.push("Already on this challan: " + already.join(", ") + ".");
        card.pasteText = "";
        if (data.missing.length) notes.push("Not found in this slum: " + data.missing.join(", ") + ".");
        data.ambiguous.forEach(function (a) { notes.push("'" + a.text + "' matches more than one household (" + a.matches.join(", ") + "); tick the right one in the lists."); });
        card.pasteNote = notes.join(" ");
        saveDraft(card); renderEditor();
      }).fail(function (xhr) { card.pasteNote = message(xhr); renderEditor(); });
    })
    .on("click", ".sd-card-retry", function () {
      var uuid = String($(this).data("uuid")), card = S.cards.filter(function (c) { return c.uuid === uuid; })[0];
      if (card) { card.error = ""; renderEditor(); loadCard(card); }
    });

  $("#sd-editor-close").on("click", function () { closeEditor(false); });
  $("#sd-discard").on("click", function () {
    if (!window.confirm("Discard the changes typed here? Nothing has been sent to AVNI.")) return;
    S.cards.forEach(function (card) { if (card.data) { card.w = freshWanted(card.data); card.pasteNote = ""; card.restored = ""; dropDraft(card.uuid); refreshCandidates(card); } });
    renderEditor();
  });
  $(document).on("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (!$("#sd-review-panel").prop("hidden")) {
      if (S.saving || !S.preview && S.reviewing) return;              // saving, or still reading: nothing to leave yet
      if (S.resultShown && !S.resultDryRun) { $("#sd-review-panel").prop("hidden", true); S.resultShown = false; unlock(); S.review.done(); }
      else backToEditing();
    } else if (!$("#sd-track").prop("hidden")) {
      if (trackItems().length && !window.confirm("Close without saving? The corrections typed here are kept on this computer until you discard them.")) return;
      closeTracking(false);
    } else if (!$("#sd-editor").prop("hidden")) closeEditor(false);
  });
  window.addEventListener("beforeunload", function (event) {
    if (config.can_save && (dirtyCards().length || trackItems().length)) { event.preventDefault(); event.returnValue = ""; }
  });
  window.addEventListener("popstate", function () {
    if (S.saving) { writeUrl(openUuids(), true); return; }        // a save in progress keeps its page
    if (T.mode === "grid") {
      if (trackItems().length) {        // the grid has no address of its own: keep it, and say how to leave it
        writeUrl(openUuids(), true);
        T.pasteNote = "Close the grid first (its Close button); your corrections are still here.";
        renderTracking();
        return;
      }
      closeTracking(true);
    }
    var open = readUrl();
    Object.keys(FILTER_IDS).forEach(function (key) { $(FILTER_IDS[key]).val(S.filters[key]); });
    showCycle();
    Object.keys(HFILTER_IDS).forEach(function (key) { $(HFILTER_IDS[key]).val(H.filters[key]); });
    showTab(S.tab);
    renderChallans();
    if (S.loaded.households === true) renderHouseholds();
    if (open.length) { if (open.join() !== openUuids().join()) openEditor(open, false); }
    else if (S.cards.length) closeEditor(true);
    if (S.house) { if (!(T.mode === "one" && T.row && T.row.uuid === S.house && T.kind === S.form)) openHouse(S.house, S.form, false); }
    else if (T.mode === "one") closeTracking(true);
  });

  /* ---- review and save ------------------------------------------------------------------------- */
  function valueText(value) {
    if (value === null || value === undefined || value === "") return "";
    if (Array.isArray(value)) return value.map(valueText).join(", ");
    if (typeof value === "object" && value.number !== undefined) return String(value.number);
    return String(value);
  }
  function fieldHtml(field) {
    var label = field.concept;
    if (field.automatic) {
      return '<div class="sd-change"><span>' + esc(label) + '</span><span class="sd-muted">kept in step automatically, so the app accepts the entry</span></div>';
    }
    var body = field.action === "add" ? '<span class="sd-new">+ ' + esc(valueText(field.new)) + "</span>" :
      field.action === "remove" ? '<span class="sd-old">' + esc(valueText(field.old)) + "</span> taken off" :
      field.action === "clear" ? '<span class="sd-old">' + esc(valueText(field.old)) + "</span> removed" :
      '<span class="sd-old">' + esc(valueText(field.old) || "empty") + '</span> → <span class="sd-new">' + esc(valueText(field.new)) + "</span>";
    return '<div class="sd-change sd-change--' + esc(field.action) + '"><span>' + esc(label) + "</span><span>" + body + "</span></div>";
  }

  $("#sd-review").on("click", function () {
    if (S.reviewing) return;       // one review at a time
    var items = dirtyCards().map(function (card) { return { uuid: card.uuid, seen: card.data.modified, wanted: wantedOf(card) }; });
    if (!items.length) return;
    busy($(this), "Reading from AVNI…");
    startReview("challan", items, {
      done: function () { closeEditor(false); S.ticked = {}; S.loaded = {}; loadChallans(); },
      reopen: function () { var open = openUuids(); openEditor(open, false); },
    }).always(function () { renderSummary(); });
  });

  function startReview(source, items, after) {
    /* A large change is reviewed in batches and shown as one review; each batch is its own logged change with the
       same reason. The server sizes the batches by the AVNI calls each will make (about a minute each), from its
       synced copy, so no request holds the page for minutes. */
    S.review = { source: source, done: after.done, reopen: after.reopen, doneLabel: after.doneLabel };
    S.preview = null; S.resultShown = false; lock();
    $("#sd-review-title").text("Reading from AVNI…"); $("#sd-review-body").html(skeletonBlocks(Math.min(items.length, 3)));
    $("#sd-review-foot").empty(); $("#sd-review-panel").prop("hidden", false);
    var chunks = [], finished = $.Deferred();
    var merged = { tokens: [], batches: [], records: [], dry_run: false, rule_notice: "", at: Date.now(), minutes: 0 };
    var next = function (index) {
      if (index >= chunks.length) {
        merged.token = merged.tokens.length && merged.tokens.every(Boolean) ? merged.tokens[0] : null;
        if (!merged.token) merged.tokens = merged.tokens.filter(Boolean);
        renderReview(merged); finished.resolve(); return;
      }
      if (chunks.length > 1) $("#sd-track-review, #sd-review").text("Reading from AVNI: batch " + (index + 1) + " of " + chunks.length + "…");
      postJSON(urls.preview, { source: source, items: chunks[index] }).done(function (data) {
        var changing = data.records.some(function (r) { return !r.empty; });
        if (changing || data.records.some(function (r) { return r.errors.length; })) {
          merged.tokens.push(data.token);
          merged.batches.push({ token: data.token, labels: data.records.filter(function (r) { return !r.empty; }).map(function (r) { return r.label; }) });
        }
        merged.records = merged.records.concat(data.records);
        merged.dry_run = merged.dry_run || data.dry_run; merged.rule_notice = merged.rule_notice || data.rule_notice;
        next(index + 1);
      }).fail(function (xhr) { renderReview({ token: null, tokens: [], records: [], failure: message(xhr, true) }); finished.resolve(); });
    };
    postJSON(urls.batches, { source: source, items: items }).done(function (plan) {
      chunks = plan.batches.map(function (indexes) { return indexes.map(function (index) { return items[index]; }); });
      merged.minutes = plan.minutes;
    }).fail(function () {        // the split is a convenience: without it, fall back to batches of the most records a save takes
      chunks = [];
      for (var at = 0; at < items.length; at += config.inline_limit) chunks.push(items.slice(at, at + config.inline_limit));
    }).always(function () { next(0); });
    return finished.promise();
  }

  function renderReview(data) {
    S.preview = data;
    $("#sd-review, #sd-track-review").removeClass("sd-busy").prop("disabled", true).text("Review open");
    var changing = data.records.filter(function (r) { return !r.empty; });
    var hasErrors = data.records.some(function (r) { return r.errors.length; });
    $("#sd-review-title").text(data.failure ? "This could not be reviewed" : hasErrors ? "Fix these first" :
      !data.token ? "Nothing would change" : data.dry_run ? "Dry run: " + plural(changing.length, "record", "records") + " would change (nothing is sent to AVNI)" :
      "Review: " + plural(changing.length, "record", "records") + " will change in AVNI");
    var html = data.failure ? '<div class="sd-error">' + esc(data.failure) + "</div>" : "";
    if (data.rule_notice) html += '<div class="sd-warning">' + esc(data.rule_notice) + "</div>";
    if (data.undo_of) html += '<p class="ac-note">This undoes change #' + esc(data.undo_of) + " (" + esc(data.label) + "). It is saved and logged as a new change.</p>";
    if (data.tokens && data.tokens.length > 1) html += '<p class="ac-note">These are saved in ' + data.tokens.length + " batches, one after the other, each about a minute of AVNI calls" +
      (data.minutes > 1 ? " (about " + data.minutes + " minutes in all)" : "") + ". Each batch is checked and logged on its own. Keep this page open until it says it is done.</p>";
    if (data.token && data.dry_run) html += '<div class="sd-warning"><span><strong>Dry run.</strong> Saving is switched off on this server: this will be checked and logged, and nothing will be sent to AVNI.</span></div>';
    data.records.forEach(function (record) {
      if (record.empty && !record.errors.length) return;
      html += '<div class="sd-review-record"><h3>' + esc(record.label) + "</h3>" +
        record.errors.map(function (error) { return '<div class="sd-error">' + esc(error) + "</div>"; }).join("") +
        record.fields.map(fieldHtml).join("") +
        (record.notes || []).map(function (note) { return '<p class="ac-note">' + esc(note) + "</p>"; }).join("") +
        record.warnings.map(function (warning) {
          return '<label class="sd-warning"><input type="checkbox" class="sd-ack" value="' + esc(warning.key) + '"><span>' + esc(warning.text) +
            (warning.blocks_phone ? "<small>The field team will not be able to save this in the app until this is corrected.</small>" : "") +
            "<small>I have checked this.</small></span></label>";
        }).join("") + "</div>";
    });
    if (data.token) {
      html += '<div class="sd-reason-box"><label class="ph-label" for="sd-category">Why is this change needed?</label>' +
        '<select class="ph-select" id="sd-category"><option value="">Choose…</option>' + config.categories.map(function (c) { return '<option value="' + esc(c[0]) + '">' + esc(c[1]) + "</option>"; }).join("") + "</select>" +
        '<label class="ph-label" for="sd-reason">' + (S.reasonPrefix ? esc(S.reasonPrefix) + "add why it is undone" : "What was wrong, and how do you know?") + "</label>" +
        '<textarea class="ph-input" id="sd-reason" placeholder="At least ' + config.min_reason + ' characters. This is kept in the change log with your name."></textarea>' +
        '<label class="ph-label" for="sd-note">Note for the team on the households touched (optional)</label><input class="ph-input" id="sd-note">' +
        '<div class="sd-error" id="sd-save-error" hidden></div></div>';
    }
    $("#sd-review-body").html(html);
    $("#sd-review-foot").html('<span class="sd-grow"></span>' + (S.review && S.review.undo ? '<a class="ph-btn" href="' + esc(urls.changes) + '">Back to the change log</a>' :
      '<button type="button" class="ph-btn" id="sd-review-back">Back to editing</button>') +
      (data.token ? '<button type="button" class="ph-btn ph-btn--primary" id="sd-save" disabled>' + (data.dry_run ? "Dry run: check " : "Save ") +
        plural(changing.length, "record", "records") + (data.dry_run ? "" : " to AVNI") + "</button>" : ""));
    $("#sd-review-panel").prop("hidden", false);
    setStep("#sd-review-panel", 1); setStep("#sd-editor", 1); setStep("#sd-track", 1);
    $("#sd-review-title").attr("tabindex", "-1").trigger("focus");
    updateSave();
  }
  function updateSave() {
    var ready = $(".sd-ack").length === $(".sd-ack:checked").length && $("#sd-category").val() &&
      String($("#sd-reason").val() || "").trim().length >= config.min_reason;       // the reason typed, not a prefilled text
    $("#sd-save").prop("disabled", !ready);
  }
  $("#sd-review-panel").on("change input", ".sd-ack, #sd-category, #sd-reason", updateSave)
    .on("click", "#sd-review-back", function () { backToEditing(); })
    .on("click", "#sd-save", function () {
      if (S.saving) return;
      // The server keeps a review for 30 minutes; a review read longer ago than that could expire half way.
      if (S.preview.at && Date.now() - S.preview.at > REVIEW_MINUTES * 60000) {
        $("#sd-save-error").text("This review was read from AVNI more than " + REVIEW_MINUTES + " minutes ago. Go back and review the changes again, so they are checked against AVNI as it is now.").prop("hidden", false);
        return;
      }
      var $button = busy($(this), "Saving… do not close this page");
      $("#sd-review-back").prop("disabled", true);
      var batches = S.preview.batches && S.preview.batches.length ? S.preview.batches : [{ token: S.preview.token, labels: [] }];
      var tokens = batches.map(function (b) { return b.token; });
      var body = { acknowledged: $(".sd-ack:checked").map(function () { return this.value; }).get(),
                   category: $("#sd-category").val(), reason: (S.reasonPrefix || "") + $("#sd-reason").val(), note: $("#sd-note").val() };
      // several batches are several entries in the log: the link shows this slum's changes
      var done = { records: [], dry_run: false, summary: [], url: urls.changes + (config.slum ? "?slum=" + config.slum.id : ""), batches: tokens.length };
      S.saving = true;
      var next = function (index) {
        if (index >= tokens.length) { S.saving = false; done.summary = done.summary.join(" · "); renderResult(done); return; }
        if (tokens.length > 1) $button.text("Saving batch " + (index + 1) + " of " + tokens.length + "… do not close this page");
        postJSON(urls.confirm, $.extend({ token: tokens[index] }, body)).done(function (data) {
          done.records = done.records.concat(data.records); done.dry_run = done.dry_run || data.dry_run;
          done.summary.push(data.summary); if (tokens.length === 1) done.url = data.url;
          next(index + 1);
        }).fail(function (xhr) {
          S.saving = false;
          var known = nothingSent(xhr);
          var why = known ? message(xhr) : "The save of batch " + (index + 1) + " did not answer (" + (xhr.status || "no connection") +
            "). It may or may not have gone through: its records are shown as unknown below. Open the change log before you try again.";
          if (!index && known) {       // nothing was sent
            $("#sd-save-error").text(why).prop("hidden", false); $("#sd-review-back").prop("disabled", false);
            if (xhr.responseJSON && xhr.responseJSON.redo) {      // the review itself must be read again
              $button.removeClass("sd-busy").prop("disabled", false).attr("id", "sd-review-again").text("Review again");
            } else {
              $button.removeClass("sd-busy").text(S.preview.dry_run ? "Dry run: check again" : "Save again"); updateSave();
            }
            return;
          }
          batches.slice(index).forEach(function (batch, offset) {
            batch.labels.forEach(function (label) {
              done.records.push({ label: label, status: !offset && !known ? "unknown" : "not_sent",
                                  status_label: !offset && !known ? "Outcome unknown" : "Not sent", error: "" });
            });
          });
          done.failure = why; done.summary = done.summary.join(" · "); renderResult(done);
        });
      };
      next(0);
    })
    .on("click", "#sd-review-again", function () { backToEditing(); })
    .on("click", "#sd-result-done", function () { $("#sd-review-panel").prop("hidden", true); S.resultShown = false; unlock(); S.review.done(); })
    .on("click", "#sd-result-edit", function () { $("#sd-review-panel").prop("hidden", true); S.resultShown = false; unlock(); S.review.reopen(); });

  function renderResult(data) {
    var bad = 0;
    savedNow(data.records);
    var rows = data.records.map(function (record) {
      var card = S.cards.filter(function (c) { return c.uuid === record.record_uuid; })[0];
      if (!SAVED[record.status]) bad += 1;
      // a dry run sent nothing, so the typed edit is kept for the real save
      else if (card && record.status !== "dry_run") { dropDraft(card.uuid); card.saved = true; }
      return '<div class="sd-review-record"><h3>' + esc(record.label) + ' <span class="sd-status sd-status--' + esc(record.status) + '">' + esc(record.status_label) + "</span></h3>" +
        (record.error ? '<div class="sd-error">' + esc(record.error) + "</div>" : "") + "</div>";
    }).join("");
    setStep("#sd-review-panel", 2);
    S.resultShown = true; S.resultDryRun = !!data.dry_run;
    $("#sd-review-title").text(data.dry_run ? "Dry run finished: nothing was sent to AVNI" : bad ? "Finished, with problems" : "Saved and checked")
      .attr("tabindex", "-1").trigger("focus");
    $("#sd-review-body").html((data.failure ? '<div class="sd-error">' + esc(data.failure) + "</div>" : "") + rows +
      (data.summary ? '<p class="ac-note">' + esc(data.summary) + "</p>" : ""));
    $("#sd-review-foot").html('<a class="ph-btn" href="' + esc(data.url) + '">See this change in the log</a><span class="sd-grow"></span>' +
      (data.dry_run ? '<button type="button" class="ph-btn" id="sd-review-back">Back to my changes</button>' :
        bad ? '<button type="button" class="ph-btn" id="sd-result-edit">Open these again</button>' : "") +
      '<button type="button" class="ph-btn ph-btn--primary" id="sd-result-done">' + esc((S.review && S.review.doneLabel) || "Back to the slum") + "</button>");
  }

  /* After a save, an open grid or entry forgets what was saved, so a second review is not judged against the old values. */
  function savedNow(records) {
    var saved = {};
    records.forEach(function (r) { if (r.record_uuid && r.status !== "dry_run" && SAVED[r.status]) saved[r.record_uuid] = true; });
    if (!T.mode || !Object.keys(saved).length) return;
    var kind = T.kind, all = T.entries, again = all.filter(function (entry) { return saved[entry.uuid]; });
    again.forEach(function (entry) { delete T.typed[entry.uuid]; dropTrackDraft(kind, entry.uuid); entry.data = null; entry.saved = true; });
    var next = function (index) {       // one after the other, as when the grid opened: each read is AVNI calls
      if (index >= again.length || T.entries !== all) return;
      var entry = again[index];
      getJSON(urls.entry.replace("KIND", encodeURIComponent(kind)).replace("UUID", encodeURIComponent(entry.uuid)))
        .done(function (data) { entry.data = data; }).fail(function (xhr) { entry.error = message(xhr); })
        .always(function () { renderTracking(); next(index + 1); });
    };
    next(0);
    S.stale = true;
  }

  /* ---- changes tab ----------------------------------------------------------------------------- */
  function loadChanges() {
    S.loaded.changes = true;
    $("#sd-change-rows").html(skeletonRows(5, 4));
    getJSON(urls.slum_changes).fail(function (xhr) {
      S.loaded.changes = false;
      $("#sd-change-rows").html('<tr><td colspan="5"><div class="sd-error">' + esc(message(xhr, true)) + ' <button type="button" class="sd-linkbtn sd-retry-changes">Try again</button></div></td></tr>');
    }).done(function (data) {
      $("#sd-change-rows").html(data.rows.map(function (row) {
        return '<tr><td><a href="' + esc(row.url) + '">' + esc(row.when) + "</a></td><td>" + esc(row.who) + "</td><td>" + esc(row.source) + ": " + plural(row.records, "record", "records") +
          "</td><td><strong>" + esc(row.category) + "</strong>: " + esc(row.reason) + '</td><td><span class="sd-status sd-status--' + esc(row.status) + '">' + esc(row.status_label) +
          (row.dry_run ? " (dry run)" : "") + "</span></td></tr>";
      }).join("") || '<tr><td colspan="5" class="sd-muted">No change has been made to this slum from the desk.</td></tr>');
    });
  }

  $(document).on("click", ".sd-retry-changes", loadChanges);

  /* ---- notes tab ------------------------------------------------------------------------------- */
  function loadNotes() {
    S.loaded.notes = true;
    $("#sd-notes").html(skeletonBlocks(2));
    getJSON(urls.notes).fail(function (xhr) {
      S.loaded.notes = false;
      $("#sd-notes").html('<div class="sd-error">' + esc(message(xhr, true)) + ' <button type="button" class="sd-linkbtn sd-retry-notes">Try again</button></div>');
    }).done(function (data) {
      $("#sd-count-notes").text(data.open || "");
      $("#sd-notes").html(data.notes.map(function (n) {
        return '<div class="sd-note' + (n.status === "done" ? " is-done" : "") + '"><div class="sd-note-body"><strong>House ' + esc(n.household_number || n.household_uuid) + "</strong> " + esc(n.text) +
          '<div class="sd-muted">' + esc(n.author) + " · " + esc(n.when) + (n.change_set ? ' · <a href="' + esc(urls.changes) + n.change_set + '/">change #' + n.change_set + "</a>" : "") + "</div></div>" +
          (n.status === "open" ? '<button type="button" class="ph-btn ph-btn--sm sd-note-done" data-id="' + n.id + '">Mark done</button>' : '<span class="sd-muted">done</span>') + "</div>";
      }).join("") || '<p class="sd-muted">No notes for this slum yet.</p>');
    });
  }
  $(document).on("click", ".sd-retry-notes", loadNotes);
  function noteError(text) { $("#sd-note-error").text(text).prop("hidden", !text); }
  $("#sd-note-add").on("click", function () {
    var $button = $(this), house = $("#sd-note-house").val().trim(), text = $("#sd-note-text").val().trim();
    if ($button.prop("disabled")) return;
    if (!house || !text) { noteError("Enter the house number and the note."); return; }
    var numbers = window.SDMatch.splitNumbers(house);
    if (numbers.length !== 1) { noteError("Enter one house number; a note is about one household."); return; }
    busy($button, "Adding…");
    var done = function () { idle($button, "Add note"); };
    postJSON(urls.resolve, { text: numbers[0] }).done(function (data) {
      if (data.found.length !== 1) {
        done();
        noteError(data.ambiguous.length ? "More than one household has the number " + numbers[0] + ": " + data.ambiguous[0].matches.join(", ") + "." :
          "No household numbered " + numbers[0] + " in this slum.");
        return;
      }
      postJSON(urls.note_add, { household_uuid: data.found[0].uuid, household_number: data.found[0].number, text: text }).done(function () {
        noteError(""); $("#sd-note-text").val(""); loadNotes();
      }).fail(function (xhr) { noteError(message(xhr, true)); }).always(done);
    }).fail(function (xhr) { done(); noteError(message(xhr, true)); });
  });
  $("#sd-notes").on("click", ".sd-note-done", function () {
    var $button = busy($(this), "Marking…");
    postJSON(urls.note_done.replace("/0/", "/" + $(this).data("id") + "/")).done(loadNotes)
      .fail(function (xhr) { idle($button, "Mark done"); $button.after('<div class="sd-error">' + esc(message(xhr, true)) + "</div>"); });
  });

  /* ---- households tab ---------------------------------------------------------------------------- */
  var PHASE_COLUMNS = ["Phase 1", "Phase 2", "Phase 3 (door)", "Septic tank"];
  function covered() {
    var map = {};
    S.rows.forEach(function (row) { row.households.forEach(function (h) { map[h.uuid + "|" + row.phase] = row.number || "(no number)"; }); });
    return map;
  }
  /* One answer for the cell and the filter: a phase the house has (ticked as given, or dated) that no challan lists. */
  function phaseShown(row, phase) { return row.given.indexOf(phase) >= 0 || !!row.dates[phase]; }
  function notOnChallan(row, phase, cover) { return S.challans === "ok" && phaseShown(row, phase) && !cover[row.uuid + "|" + phase]; }
  function loadHouseholds() {
    if (S.loaded.households === "loading") return H.request;
    S.loaded.households = "loading";
    if (!H.rows.length) $("#sd-household-rows").html(skeletonRows(10, 8));
    H.request = getJSON(urls.households).done(function () { S.loaded.households = true; })
      .fail(function () { S.loaded.households = false; });
    return H.request.done(function (data) {
      H.rows = data.rows; H.forms = data.forms || {}; H.order = data.order || []; H.byUuid = {};
      data.rows.forEach(function (row) { H.byUuid[row.uuid] = row; });
      useForm(T.kind && H.forms[T.kind] ? T.kind : (H.order[0] || ""));
      $("#sd-grid-kind").html(H.order.map(function (kind) { return '<option value="' + esc(kind) + '">' + esc(H.forms[kind].label) + "</option>"; }).join(""));
      $("#sd-count-households").text(data.rows.length);
      $("#sd-hsynced").text(data.copy_synced || "not synced yet");
      var statuses = {};
      data.rows.forEach(function (row) { if (row.status) statuses[row.status] = 1; });
      $("#sd-hstatus").html('<option value="">Any status</option>' + Object.keys(statuses).sort().map(function (st) { return '<option value="' + esc(st) + '">' + esc(st) + "</option>"; }).join(""));
      if (H.filters.hstatus && !statuses[H.filters.hstatus]) { H.filters.hstatus = ""; writeUrl(openUuids(), false); }
      $("#sd-hstatus").val(H.filters.hstatus);
      $("#sd-hphase").html('<option value="">Any phase</option><option value="none">No record yet</option>' + PHASE_COLUMNS.map(function (p) { return '<option value="' + esc(p) + '">' + esc(p) + " given</option>"; }).join("")).val(H.filters.hphase);
      renderHouseholds();
    }).fail(function (xhr) { $("#sd-household-rows").html('<tr><td colspan="10"><div class="sd-error">' + esc(message(xhr)) +
      ' <button type="button" class="sd-linkbtn sd-retry-households">Try again</button></div></td></tr>'); });
  }
  $(document).on("click", ".sd-retry-households", function () { loadHouseholds(); });
  function shownHouseholds() {
    var f = H.filters, keys = window.SDMatch.searchKeys(f.hq), cover = covered();
    return H.rows.filter(function (row) {
      if (!window.SDMatch.matches(keys, row.number)) return false;
      if (f.hstatus && row.status !== f.hstatus) return false;
      if (f.hphase === "none" && Object.keys(row.forms).length) return false;
      if (f.hphase && f.hphase !== "none" && row.given.indexOf(f.hphase) < 0) return false;
      if (f.hflag === "notes" && !row.notes) return false;
      if (f.hflag === "nochallan" && !PHASE_COLUMNS.some(function (p) { return notOnChallan(row, p, cover); })) return false;
      return true;
    });
  }
  function renderHouseholds() {
    var rows = shownHouseholds(), cover = covered(), limit = 400;
    H.shown = rows.slice(0, limit);
    $("#sd-household-rows").html(H.shown.map(function (row) {
      var phases = PHASE_COLUMNS.map(function (p) {
        if (!phaseShown(row, p)) return '<td class="sd-muted" data-label="' + esc(p) + '">—</td>';
        var number = cover[row.uuid + "|" + p];
        var note = S.challans === "loading" ? bar(50) : S.challans !== "ok" ? '<div class="sd-nochallan">challans not loaded</div>' :
          number ? '<div class="sd-onchallan">on challan ' + esc(number) + "</div>" : '<div class="sd-nochallan">not on any challan</div>';
        return '<td class="sd-nowrap" data-label="' + esc(p) + '">' + esc(row.dates[p] || "no date") + note + "</td>";
      }).join("");
      var counts = row.counts || {};
      var kinds = H.order.filter(function (kind) { return row.forms[kind]; }), has = kinds.length > 0;
      return '<tr class="' + (has ? "sd-click" : "") + (H.ticked[row.uuid] ? " is-ticked" : "") + '" data-house="' + esc(row.uuid) + '">' +
        '<td class="sd-tick">' + (has ? '<input type="checkbox" class="sd-htick" aria-label="Tick house ' + esc(row.number) + '"' + (H.ticked[row.uuid] ? " checked" : "") + ">" : "") + "</td>" +
        "<td><strong>" + esc(row.number) + "</strong></td>" +
        '<td data-label="Records">' + (has ? kinds.map(function (kind) {
          return '<span class="sd-tag">' + esc(FORM_TAGS[kind] || kind) + (counts[kind] > 1 ? " ×" + counts[kind] : "") + "</span>";
        }).join(" ") : '<span class="sd-muted">none yet</span>') + "</td>" +
        '<td data-label="Status">' + esc(row.status) + "</td>" + phases +
        '<td class="sd-nowrap" data-label="Changed in AVNI">' + esc(row.updated_shown) + "</td><td>" + (row.notes ? '<span class="sd-flag">' + row.notes + " open</span>" : "") + "</td></tr>";
    }).join("") || '<tr><td colspan="10" class="sd-muted">' + (!H.rows.length ? "No household of this slum is in the web app's copy yet." +
        (S.hasLocation !== false ? " Press Sync now to read them from AVNI." : "") :
      window.SDMatch.searchKeys(H.filters.hq).length ? "No house numbered " +
      esc(window.SDMatch.searchKeys(H.filters.hq).join(", ")) + " in this slum" + (H.filters.hstatus || H.filters.hphase || H.filters.hflag ? " with these filters" : "") + "." :
      H.filters.hflag === "nochallan" && S.challans !== "ok" ? "The challans are not loaded, so this cannot be judged." : "No household matches these filters.") + "</td></tr>");
    $("#sd-hmore").text(rows.length > limit ? "Showing the first " + limit + " of " + rows.length + ". Narrow the filters to see the rest." : "");
    var tickable = H.shown.filter(function (row) { return Object.keys(row.forms).length; });
    $("#sd-htick-all").prop("checked", tickable.length > 0 && tickable.every(function (row) { return H.ticked[row.uuid]; }));
    var count = Object.keys(H.ticked).length;
    $("#sd-grid-open").prop("disabled", !count).text("Edit ticked in the grid (" + count + ")");
  }
  Object.keys(HFILTER_IDS).forEach(function (key) {
    $(HFILTER_IDS[key]).on("input change", function () {
      if (H.filters[key] === $(this).val()) return;
      H.filters[key] = $(this).val(); renderHouseholds(); writeUrl(openUuids(), false); });
  });
  $("#sd-hclear").on("click", function () {
    Object.keys(HFILTER_IDS).forEach(function (key) { H.filters[key] = ""; $(HFILTER_IDS[key]).val(""); });
    renderHouseholds(); writeUrl(openUuids(), false);
  });
  $("#sd-household-rows").on("click", "tr.sd-click", function (event) {
    var house = String($(this).data("house"));
    if ($(event.target).is("input")) {
      if (event.target.checked) H.ticked[house] = 1; else delete H.ticked[house];
      renderHouseholds();
      return;
    }
    openHouse(house, "", true);
  });
  function openHouse(house, kind, push) {
    /* One household: the form asked for, or the first it has (tracking, then daily reporting, then the factsheet). */
    var open = function () {
      var row = H.byUuid[house];
      if (!row) { $("#sd-hint").text("The household asked for in the address is not in this slum's copy (it may have moved or been voided)."); return; }
      var chosen = row.forms[kind] ? kind : H.order.filter(function (k) { return row.forms[k]; })[0];
      if (chosen) openTracking([row.forms[chosen]], "one", push, chosen, row);
    };
    if (H.rows.length) open(); else loadHouseholds().done(open);
  }
  $("#sd-htick-all").on("change", function () {
    var on = this.checked;
    (H.shown || []).forEach(function (row) { if (!Object.keys(row.forms).length) return; if (on) H.ticked[row.uuid] = 1; else delete H.ticked[row.uuid]; });
    renderHouseholds();
  });
  $("#sd-grid-open").on("click", function () {
    var kind = $("#sd-grid-kind").val() || H.order[0], label = H.forms[kind] ? H.forms[kind].label : kind;
    var entries = Object.keys(H.ticked).map(function (house) { return H.byUuid[house] && H.byUuid[house].forms[kind]; }).filter(Boolean);
    if (!entries.length) { window.alert("None of the ticked households has a " + label + " record. Choose another form beside the button."); return; }
    if (entries.length > config.max_records) { window.alert("At most " + config.max_records + " households can be corrected together. Untick some."); return; }
    var left = Object.keys(H.ticked).filter(function (house) { return !(H.byUuid[house] && H.byUuid[house].forms[kind]); })
      .map(function (house) { return H.byUuid[house] ? H.byUuid[house].number : house; });
    if (left.length && !window.confirm("These ticked houses have no " + label + " record and will be left out: " + left.join(", ") + ". Continue?")) return;
    openTracking(entries, "grid", false, kind, null);
  });

  /* ---- tracking entries: one household, or many in a grid ------------------------------------------ */
  function typedOf(uuid, name) { T.typed[uuid] = T.typed[uuid] || {}; return T.typed[uuid][name]; }
  function decide(q, cur, state) {
    /* null = no change. An empty input never removes a value: removing is its own tick. */
    if (!state) return null;
    if (state.rm) return { clear: true };
    var old = cur ? cur.value : null, raw = state.raw;
    if (q.type === "Coded" && q.multi) {
      raw = raw || [];
      if (!raw.length) return null;
      return sameSet(raw, Array.isArray(old) ? old : (old ? [old] : [])) ? null : { value: raw };
    }
    raw = String(raw === null || raw === undefined ? "" : raw).trim();
    if (!raw) return null;
    if (q.type === "Numeric") return (old !== null && old !== undefined && Number(raw) === Number(old)) || isNaN(Number(raw)) ? null : { value: Number(raw) };
    return old !== null && old !== undefined && raw === String(old) ? null : { value: raw };
  }
  function widget(q, cur, state, prefill, uuid, house) {
    var old = cur ? cur.value : null, has = old !== null && old !== undefined && old !== "";
    var raw = state ? state.raw : (prefill && has ? old : (q.multi ? [] : ""));
    var label = q.label + (uuid === "fill" ? ", for every row" : house ? ", house " + house : "");
    var attrs = ' data-q="' + esc(q.name) + '" data-uuid="' + esc(uuid) + '" aria-label="' + esc(label) + '"', html;
    if (q.type === "Coded" && q.multi && prefill) {
      html = '<div class="sd-choices">' + q.answers.map(function (a) {
        var on = (raw || []).indexOf(a) >= 0;
        return '<label class="sd-choice' + (on ? " is-on" : "") + '"><input type="checkbox" class="sd-in sd-in-multi"' + attrs + ' value="' + esc(a) + '"' + (on ? " checked" : "") + "> " + esc(a) + "</label>";
      }).join("") + "</div>";
    } else if (q.type === "Coded" && q.multi) {
      html = '<select multiple class="ph-select sd-in"' + attrs + ">" + q.answers.map(function (a) { return '<option value="' + esc(a) + '"' + ((raw || []).indexOf(a) >= 0 ? " selected" : "") + ">" + esc(a) + "</option>"; }).join("") + "</select>";
    } else if (q.type === "Coded") {
      html = '<select class="ph-select sd-in"' + attrs + '><option value="">' + (prefill && has ? "" : "(no change)") + "</option>" + q.answers.map(function (a) { return '<option value="' + esc(a) + '"' + (raw === a ? " selected" : "") + ">" + esc(a) + "</option>"; }).join("") + "</select>";
    } else {
      html = '<input class="ph-input sd-in" type="' + (q.type === "Date" ? "date" : q.type === "Numeric" ? "number" : "text") + '"' + (q.type === "Numeric" ? ' step="any"' : "") +
        (q.type === "Date" ? ' max="' + today() + '"' : "") + attrs + ' value="' + esc(raw) + '">' + (q.type === "Date" && raw ? '<span class="sd-dayshown">' + esc(dayText(raw)) + "</span>" : "");
    }
    /* Any answer can be asked to be removed; a mandatory one only goes if the app hides its question (the server decides). */
    if (has && uuid !== "fill") html += '<label class="sd-remove"><input type="checkbox" class="sd-rm"' + attrs + (state && state.rm ? " checked" : "") + "> " +
      (q.mandatory ? "remove (only if the app hides this question)" : "remove value") + "</label>";
    return '<div class="sd-w' + (state && state.rm ? " is-removed" : "") + '">' + html + "</div>";
  }
  function show(cur) {
    if (!cur) return "";
    return Array.isArray(cur.shown) ? cur.shown.join(", ") : String(cur.shown === null || cur.shown === undefined ? "" : cur.shown);
  }
  function wantedFor(entry) {
    var set = {}, clear = [], typed = T.typed[entry.uuid] || {};
    if (!entry.data) return null;
    Object.keys(typed).forEach(function (name) {
      var q = H.byName[name], result = q && q.editable ? decide(q, entry.data.values[name], typed[name]) : null;
      if (result && result.clear) clear.push(name); else if (result) set[name] = result.value;
    });
    return Object.keys(set).length || clear.length ? { set: set, clear: clear } : null;
  }
  /* Corrections typed into an entry are kept on this computer until they are saved or discarded, tied to the
     version of the entry they were typed on (as challan drafts are). */
  function trackDraftKey(kind, uuid) { return "sd-tdraft-" + config.slum.id + "-" + kind + "-" + uuid; }
  function dropTrackDraft(kind, uuid) { try { window.sessionStorage.removeItem(trackDraftKey(kind, uuid)); } catch (e) { /* ignore */ } }
  function saveTrackDrafts() {
    T.entries.forEach(function (entry) {
      if (!entry.data) return;
      try {
        if (wantedFor(entry)) window.sessionStorage.setItem(trackDraftKey(T.kind, entry.uuid), JSON.stringify({ base: entry.data.modified, at: nowText(), typed: T.typed[entry.uuid] }));
        else dropTrackDraft(T.kind, entry.uuid);
      } catch (e) { /* storage full or blocked: the corrections are simply not kept across reloads */ }
    });
  }
  function restoreTrackDraft(entry) {
    try {
      var draft = JSON.parse(window.sessionStorage.getItem(trackDraftKey(T.kind, entry.uuid)) || "null");
      if (!draft) return;
      if (draft.base !== entry.data.modified) {
        dropTrackDraft(T.kind, entry.uuid);
        entry.restored = "Your unsaved corrections were dropped because this entry was changed in AVNI since.";
        return;
      }
      if (T.typed[entry.uuid] && Object.keys(T.typed[entry.uuid]).length) return;       // what is typed now wins
      T.typed[entry.uuid] = draft.typed || {};
      entry.restored = "Your unsaved corrections from " + draft.at + " were restored.";
      if (T.mode === "grid") Object.keys(T.typed[entry.uuid]).forEach(function (name) { if (T.chosen.indexOf(name) < 0 && H.byName[name]) T.chosen.push(name); });
    } catch (e) { /* an unreadable draft: start clean */ }
  }
  function trackItems() {
    return T.entries.map(function (entry) { var wanted = wantedFor(entry); return wanted ? { uuid: entry.uuid, seen: entry.data.modified, wanted: wanted } : null; }).filter(Boolean);
  }

  function openTracking(uuids, mode, push, kind, row, typed) {
    if (!T.mode) T.returnFocus = document.activeElement;
    T.mode = mode; T.typed = typed || {}; T.row = row || null; T.pasteNote = ""; T.pushed = !!push;
    T.quick = { phase: 0, materials: {}, date: "", challan: "", bill: "", note: "" };
    T.oldDays = undefined; T.oldError = "";
    if (kind && H.forms[kind]) useForm(kind);
    T.entries = uuids.map(function (uuid) { return { uuid: uuid, data: null, error: "" }; });
    try { T.chosen = JSON.parse(window.localStorage.getItem("sd-grid-questions-" + T.kind) || "[]"); } catch (e) { T.chosen = []; }
    $("#sd-track").prop("hidden", false);
    setStep("#sd-track", 0);
    if (push || mode === "one") writeUrl(openUuids(), !!push);
    var ready = H.rows.length ? $.Deferred().resolve() : loadHouseholds();
    $.when(ready).always(function () {
      if (kind && H.forms[kind]) useForm(kind);
      T.chosen = T.chosen.filter(function (name) { return H.byName[name] && H.byName[name].editable; });
      renderTracking();
      var next = function (index) {
        if (index >= T.entries.length) return;
        var entry = T.entries[index];
        if (T.entries[index] !== entry) return;
        getJSON(urls.entry.replace("KIND", encodeURIComponent(T.kind)).replace("UUID", encodeURIComponent(entry.uuid))).done(function (data) {
          entry.data = data; restoreTrackDraft(entry); if (mode === "one") loadEntryNotes(entry);
        }).fail(function (xhr) { entry.error = message(xhr); }).always(function () { renderTracking(); next(index + 1); });
      };
      next(0);       // one after the other: each read is two AVNI calls
      $("#sd-track-title").attr("tabindex", "-1").trigger("focus");
    });
  }
  function latestEntries() {
    var kind = T.kind, all = T.entries, entries = all.filter(function (entry) { return entry.data; });
    T.reading = true; renderTracking();
    var next = function (index) {
      if (T.entries !== all) { T.reading = false; return; }       // the editor was closed or another one opened
      if (index >= entries.length) { T.reading = false; S.stale = true; renderTracking(); return; }
      var entry = entries[index];
      getLatest(kind, entry.uuid).then(function () {
        return getJSON(urls.entry.replace("KIND", encodeURIComponent(kind)).replace("UUID", encodeURIComponent(entry.uuid)));
      }).done(function (data) { entry.data = data; entry.latestError = ""; restoreTrackDraft(entry); })
        .fail(function (xhr) { entry.latestError = "This entry could not be read again: " + message(xhr, true) + " What is shown is from " + (entry.data ? entry.data.read_at : "before") + "."; })
        .always(function () { next(index + 1); });
    };
    next(0);
  }
  $(document).on("click", ".sd-track-latest", latestEntries);
  function closeTracking(fromHistory) {
    if (S.saving) return;
    if (S.stale) { S.stale = false; loadHouseholds(); }
    var wasOne = T.mode === "one", pushed = T.pushed;
    T.mode = ""; T.entries = []; T.typed = {}; T.row = null; T.pushed = false; unlock();
    $("#sd-track").prop("hidden", true);
    if (!fromHistory && wasOne) { if (pushed) window.history.back(); else writeUrl(openUuids(), false); }
    if (T.returnFocus && document.body.contains(T.returnFocus)) T.returnFocus.focus();
  }
  function loadEntryNotes(entry) {
    getJSON(urls.notes, { household: entry.data.household.uuid }).done(function (data) { entry.notes = data.notes; renderTracking(); });
  }

  function oneHtml(entry) {
    if (entry.error) return '<div class="sd-error">' + esc(entry.error) + "</div>";
    if (!entry.data) return skeletonCard(8);
    var d = entry.data, page = "", closed = d.voided || d.cancelled, html = formTabs() + entryPicker();
    if (entry.latestError) html += '<div class="sd-error">' + esc(entry.latestError) + "</div>";
    if (entry.restored) html += '<div class="ac-result ac-result--warn">' + esc(entry.restored) + "</div>";
    html += oldDateHtml(entry);
    if (!closed) html += quickHtml(entry);
    if (d.busy) html += '<div class="sd-error">' + esc(d.busy) + " is saving this entry right now.</div>";
    if (closed) html += '<div class="sd-error">This entry is ' + (d.voided ? "voided" : "cancelled") + " in AVNI and cannot be changed.</div>";
    H.questions.forEach(function (q) {
      if (q.page !== page) { page = q.page; html += '<div class="sd-page-title">' + esc(page) + "</div>"; }
      var cur = d.values[q.name], state = typedOf(entry.uuid, q.name), changed = q.editable && !closed && decide(q, cur, state);
      var body = q.type === "QuestionGroup" ? "" : q.editable && !closed ? widget(q, cur, state, true, entry.uuid, d.household.number) +
          '<span class="sd-was-slot">' + wasText(q, cur, state) + "</span>" :
        '<div class="sd-readonly">' + (/Image|Video|File|Audio/.test(q.type) ? (cur ? "Photo or file on record (view only)" : "—") : esc(show(cur) || "—")) + "</div>";
      var isHidden = (d.hidden || []).indexOf(q.name) >= 0;
      html += '<div class="sd-q' + (q.parent ? " is-child" : "") + (changed ? " is-changed" : "") + '"><div class="sd-q-label">' + esc(q.label) +
        (q.mandatory ? ' <span class="sd-muted">(mandatory while shown)</span>' : "") +
        (isHidden ? ' <span class="sd-tag" title="The form\'s rules hide this question for the values this entry holds now">hidden in the app now</span>' : "") + "</div><div>" + body + "</div></div>";
    });
    var notes = (entry.notes || []).map(function (n) { return '<div class="sd-note' + (n.status === "done" ? " is-done" : "") + '"><div class="sd-note-body">' + esc(n.text) + '<div class="sd-muted">' + esc(n.author) + " · " + esc(n.when) + "</div></div></div>"; }).join("");
    html += '<div class="sd-page-title">Notes for house ' + esc(d.household.number) + '</div><div class="sd-note-form"><input class="ph-input sd-grow" id="sd-entry-note" value="' + esc(T.noteText || "") +
      '" aria-label="Note for the team about house ' + esc(d.household.number) + '" placeholder="Write a note for the team about this household"><button type="button" class="ph-btn" id="sd-entry-note-add">Add note</button></div>' +
      (T.noteError ? '<div class="sd-error">' + esc(T.noteError) + "</div>" : "") + (notes || '<p class="sd-muted">No notes yet.</p>');
    var history = (d.history || []).map(function (h) { return '<li><a href="' + esc(h.url) + '">' + esc(h.when) + "</a> " + esc(h.who) + ": " + esc(h.reason) + ' <span class="sd-muted">' + esc(h.result) + "</span></li>"; }).join("");
    if (history) html += '<div class="sd-page-title">Earlier desk changes to this entry</div><ul class="sd-warnings">' + history + "</ul>";
    return html;
  }
  /* ---- old-date corrections on one entry: the day until which the field team may correct it although it is old ---- */
  function oldDays(text) {
    /* a whole number of days within the allowed range, or 0 */
    var od = config.old_date, value = String(text === undefined || text === null ? "" : text).trim();
    if (!/^\d+$/.test(value)) return 0;
    var count = Number(value);
    return count >= od.min && count <= od.max ? count : 0;
  }
  function addDays(iso, count) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || ""));
    return m ? new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + count)).toISOString().slice(0, 10) : "";
  }
  function oldUntilText(today, count) {
    var od = config.old_date;
    return count ? "until " + dayText(addDays(today, count)) + " (that day included)" : "Write a whole number of days from " + od.min + " to " + od.max + ".";
  }
  function oldDateHtml(entry) {
    var d = entry.data, od = config.old_date, st = d.old_date;
    if (!od || !st || od.kinds.indexOf(T.kind) < 0) return "";
    var closed = d.voided || d.cancelled;
    var html = '<div class="sd-olddate' + (st.active ? " is-on" : "") + '" role="group" aria-label="Old-date corrections">';
    if (st.active) {
      html += '<div class="sd-olddate-title">Old-date corrections allowed until ' + esc(st.until_shown) + "</div>" +
        '<div class="sd-muted">Until that day (India time, included) the field team can correct this entry in the app although it is old. After it, the entry is locked as before.</div>';
    } else {
      html += '<div class="sd-olddate-title">Old-date corrections</div><div class="sd-muted">' +
        (st.ended ? "They were allowed until " + esc(st.until_shown) + "; that day has passed. " : "") +
        "The app's time limits and locks apply to this entry. Allow corrections for a few days when the field team must correct it although it is old.</div>";
    }
    if (config.can_save && !closed) {
      var typed = T.oldDays === undefined ? String(od["default"]) : T.oldDays, count = oldDays(typed);
      html += '<div class="sd-olddate-row"><label for="sd-olddate-days">' + (st.active ? "Change to" : "Allow for") + "</label>" +
        '<input type="number" class="ph-input" id="sd-olddate-days" min="' + od.min + '" max="' + od.max + '" step="1" value="' + esc(typed) + '"> days' +
        '<span class="sd-muted" id="sd-olddate-until">' + esc(oldUntilText(d.today, count)) + "</span>" +
        '<button type="button" class="ph-btn ph-btn--sm" id="sd-olddate-allow"' + (count ? "" : " disabled") + ">" +
        (st.active ? "Change the day…" : "Allow old-date corrections…") + "</button>" +
        (st.active ? '<button type="button" class="ph-btn ph-btn--sm" id="sd-olddate-end">End early…</button>' : "") + "</div>" +
        (T.oldError ? '<div class="sd-error">' + esc(T.oldError) + "</div>" : "");
    }
    return html + "</div>";
  }
  function startOldDate(wanted, $button) {
    /* Saved on its own through the usual review: reason, change log, read back from AVNI. */
    var entry = T.entries[0];
    if (S.reviewing || !entry || !entry.data) return;
    if (trackItems().length) {
      T.oldError = "Save or discard the corrections typed on this entry first: allowing old-date corrections is saved on its own.";
      renderTracking(); return;
    }
    T.oldError = "";
    busy($button, "Reading from AVNI…");
    var kind = T.kind, row = T.row;
    var reopen = function () { S.loaded.changes = false; S.stale = true; openTracking([entry.uuid], "one", false, kind, row, {}); };
    startReview(kind, [{ uuid: entry.uuid, seen: entry.data.modified, wanted: wanted }], { done: reopen, reopen: reopen, doneLabel: "Back to the entry" }).always(function () {
      if (S.preview && S.preview.token) { $("#sd-category").val(config.old_date.category); updateSave(); }
      renderTracking();
    });
  }
  /* What the one-entry editor says beside an answer: what it was, or that an emptied box changes nothing. */
  function wasText(q, cur, state) {
    var has = cur && cur.value !== null && cur.value !== undefined && cur.value !== "" && !(Array.isArray(cur.value) && !cur.value.length);
    if (state && !state.rm && has && (Array.isArray(state.raw) ? !state.raw.length : !String(state.raw === null || state.raw === undefined ? "" : state.raw).trim())) {
      return '<span class="sd-hint">An empty answer changes nothing. To remove it, tick “remove value”.</span>';
    }
    return decide(q, cur, state) ? '<span class="sd-was">was ' + esc(show(cur) || "empty") + "</span>" : "";
  }
  /* A house with several entries of this form: choose which one to open (the newest is opened first). */
  function entryPicker() {
    var all = T.row && T.row.all_entries ? T.row.all_entries[T.kind] || [] : [];
    if (all.length < 2) return "";
    var current = T.entries[0] && T.entries[0].uuid;
    return '<div class="sd-formtabs sd-entrytabs"><span class="sd-muted">' + esc(plural(all.length, "entry", "entries")) + " of this form:</span>" + all.map(function (e, index) {
      return '<button type="button" class="sd-formtab sd-entry-pick' + (e.uuid === current ? " is-on" : "") + '" data-uuid="' + esc(e.uuid) + '">' +
        esc(e.day_shown || "no date") + (index ? "" : " (newest)") + "</button>";
    }).join("") + "</div>";
  }
  function gridHtml() {
    var loaded = T.entries.filter(function (e) { return e.data || e.error; }).length, editable = H.questions.filter(function (q) { return q.editable && T.chosen.indexOf(q.name) < 0; });
    var pages = {}, order = [];
    editable.forEach(function (q) { if (!pages[q.page]) { pages[q.page] = []; order.push(q.page); } pages[q.page].push(q); });
    var html = quickHtml(null) + '<div class="sd-grid-tools"><select class="ph-select" id="sd-grid-add"><option value="">+ Add a question to correct…</option>' + order.map(function (pg) {
      return '<optgroup label="' + esc(pg) + '">' + pages[pg].map(function (q) { return '<option value="' + esc(q.name) + '">' + esc(q.label) + "</option>"; }).join("") + "</optgroup>";
    }).join("") + '</select><span class="sd-muted">' + (loaded < T.entries.length ? "Reading from AVNI: " + loaded + " of " + T.entries.length + "…" : plural(T.entries.length, "entry", "entries") + " read from AVNI.") +
      " An empty cell changes nothing. To remove a value, tick “remove value”. You can paste a column or block copied from Excel.</span></div>";
    if (T.pasteNote) html += '<div class="ac-result ac-result--warn">' + esc(T.pasteNote) + "</div>";
    if (!T.chosen.length) return html + '<p class="sd-muted">Choose the questions you want to correct. Each becomes a column.</p>';
    var qs = T.chosen.map(function (name) { return H.byName[name]; });
    html += '<div class="sd-grid-wrap"><table class="sd-grid"><thead><tr><th>House</th>' + qs.map(function (q) {
      return "<th>" + esc(q.label) + ' <button type="button" class="ph-btn ph-btn--sm sd-grid-drop" data-q="' + esc(q.name) + '" title="Take this column out">✕</button><div class="sd-muted">' + esc(q.page) + "</div></th>";
    }).join("") + '</tr></thead><tbody><tr class="sd-fill"><td>Fill every row</td>' + qs.map(function (q) {
      return "<td>" + widget(Object.assign({}, q, { mandatory: true }), null, typedOf("fill", q.name), false, "fill") + '<button type="button" class="ph-btn ph-btn--sm sd-grid-fill" data-q="' + esc(q.name) + '">Apply to all rows</button>' +
        (q.type === "Coded" && q.multi ? '<div class="sd-muted">replaces the whole answer in every row</div>' : "") + "</td>";
    }).join("") + "</tr>";
    T.entries.forEach(function (entry) {
      var closed = entry.data && (entry.data.voided || entry.data.cancelled);
      html += "<tr><td>" + (entry.data ? esc(entry.data.household.number) : entry.error ? "" : bar(60)) + (entry.error ? '<div class="sd-error">' + esc(entry.error) + "</div>" : "") +
        (entry.latestError ? '<div class="sd-error">' + esc(entry.latestError) + "</div>" : "") +
        (entry.restored ? '<div class="sd-muted">' + esc(entry.restored) + "</div>" : "") +
        (closed ? '<div class="sd-error">' + (entry.data.voided ? "voided" : "cancelled") + " in AVNI: cannot be changed</div>" : "") + "</td>";
      qs.forEach(function (q) {
        if (!entry.data) { html += "<td>" + (entry.error ? "" : bar(WIDTHS[html.length % WIDTHS.length])) + "</td>"; return; }
        var cur = entry.data.values[q.name], state = typedOf(entry.uuid, q.name);
        if (closed) { html += '<td><div class="sd-now">now: ' + esc(show(cur) || "—") + "</div></td>"; return; }
        html += '<td class="' + (decide(q, cur, state) ? "is-changed" : "") + '"><div class="sd-now" title="' + esc(show(cur)) + '">now: ' + esc(show(cur) || "—") + "</div>" +
          widget(q, cur, state, q.type === "Coded" && q.multi, entry.uuid, entry.data.household.number) + "</td>";
      });
      html += "</tr>";
    });
    return html + "</tbody></table></div>";
  }
  function renderTracking() {
    if (!T.mode) return;
    var focused = document.activeElement, key = focused && $(focused).hasClass("sd-in") ? $(focused).data("uuid") + "|" + $(focused).data("q") : "";
    var first = T.entries[0];
    var formLabel = H.forms[T.kind] ? H.forms[T.kind].label : "Entry";
    $("#sd-track-title").text(T.mode === "grid" ? formLabel + ": correct " + plural(T.entries.length, "household", "households") + " together" :
      formLabel + (first && first.data ? ", house " + first.data.household.number + " · last changed in AVNI " + first.data.modified_shown + " " + first.data.modified_by : ""));
    var loaded = T.entries.filter(function (entry) { return entry.data; });
    $("#sd-track-body").html((loaded.length ? '<p class="sd-freshline">' + latestButton("sd-track-latest", "", loaded[0].data.read_at, T.reading) + "</p>" : "") +
      (T.mode === "grid" ? gridHtml() : oneHtml(first)));
    readOnly("#sd-track-body");
    if (key) $("#sd-track-body .sd-in").filter(function () { return $(this).data("uuid") + "|" + $(this).data("q") === key; }).first().trigger("focus");
    trackSummary();
  }
  function trackSummary() {
    if (S.reviewing) return;
    saveTrackDrafts();
    var items = trackItems(), cells = 0, removed = 0;
    items.forEach(function (item) { cells += Object.keys(item.wanted.set).length + item.wanted.clear.length; removed += item.wanted.clear.length; });
    $("#sd-track-summary").html(items.length ? esc(plural(cells, "answer", "answers") + " changed in " + plural(items.length, "entry", "entries")) +
      (removed ? ' · <span class="sd-minus">' + esc(plural(removed, "value", "values")) + " will be removed</span>" : "") : "No changes yet.");
    $("#sd-track-review").removeClass("sd-busy").prop("disabled", !items.length || !config.can_save).text(config.can_save ? "Review changes" : "You can read, not save");
    $("#sd-track-discard").prop("disabled", !items.length);
  }
  function saveChosen() {
    try { window.localStorage.setItem("sd-grid-questions-" + T.kind, JSON.stringify(T.chosen)); } catch (e) { /* ignore */ }
  }
  function formTabs() {
    /* The household's other forms, one click away. */
    if (!T.row) return "";
    var kinds = H.order.filter(function (kind) { return T.row.forms[kind]; });
    if (kinds.length < 2) return "";
    return '<div class="sd-formtabs">' + kinds.map(function (kind) {
      return '<button type="button" class="sd-formtab' + (kind === T.kind ? " is-on" : "") + '" data-kind="' + esc(kind) + '">' + esc(H.forms[kind].label) + "</button>";
    }).join("") + "</div>";
  }
  function quickHtml(entry) {
    /* Daily reporting keeps one date per material. This fills a whole phase from one date. */
    if (!H.phases.length) return "";
    var q = T.quick, phase = H.phases[q.phase] || H.phases[0];
    return '<div class="sd-quick"><div class="sd-quick-title">Fill a phase in one go</div>' +
      '<p class="ac-note">Choose the phase and its materials, give the date once, and every chosen material gets that date' +
      (T.mode === "grid" ? " in every row. Their columns are added to the grid." : ". The phase is also marked as given.") + " Nothing is saved until you review.</p>" +
      '<div class="sd-quick-row"><label>Phase <select class="ph-select" id="sd-quick-phase">' + H.phases.map(function (p, index) {
        return '<option value="' + index + '"' + (index === Number(q.phase) ? " selected" : "") + ">" + esc(p.label) + "</option>"; }).join("") + "</select></label>" +
      '<div class="sd-choices">' + phase.materials.map(function (m) {
        var now = entry && entry.data && entry.data.values[m.date] ? " (now " + entry.data.values[m.date].shown + ")" : "";
        return '<label class="sd-choice' + (q.materials[m.label] ? " is-on" : "") + '"><input type="checkbox" class="sd-quick-material" value="' + esc(m.label) + '"' + (q.materials[m.label] ? " checked" : "") + "> " + esc(m.label + now) + "</label>";
      }).join("") + "</div></div>" +
      '<div class="sd-quick-row"><label>Date given <input type="date" class="ph-input" id="sd-quick-date" max="' + today() + '" value="' + esc(q.date) + '"></label>' +
      '<label>Challan number <input class="ph-input" id="sd-quick-challan" value="' + esc(q.challan) + '" placeholder="leave empty to keep"></label>' +
      '<label>Bill number <input class="ph-input" id="sd-quick-bill" value="' + esc(q.bill) + '" placeholder="leave empty to keep"></label>' +
      '<button type="button" class="ph-btn ph-btn--primary" id="sd-quick-apply">Fill these in</button></div>' +
      (q.note ? '<p class="sd-quick-note">' + esc(q.note) + "</p>" : "") + "</div>";
  }
  function quickApply() {
    var q = T.quick, phase = H.phases[q.phase] || H.phases[0];
    var chosen = phase.materials.filter(function (m) { return q.materials[m.label]; });
    if (!chosen.length || !q.date) { q.note = "Tick at least one material and give the date."; renderTracking(); return; }
    if (q.date > today()) { q.note = "The date given cannot be in the future."; renderTracking(); return; }
    var reading = T.entries.filter(function (e) { return !e.data && !e.error; }).length;
    if (reading) { q.note = "Wait a moment: " + plural(reading, "entry is", "entries are") + " still being read from AVNI, and would be left out."; renderTracking(); return; }
    var answers = {};
    // The phase question opens the dates it governs; the septic tank date is opened by the agreement, not by phase 3.
    if (chosen.some(function (m) { return m.shown_by === "gate"; })) answers[phase.gate] = "Yes";
    chosen.forEach(function (m) {
      answers[m.date] = q.date;
      if (q.challan.trim() && m.challan) answers[m.challan] = q.challan.trim();
      if (q.bill.trim() && m.bill) answers[m.bill] = q.bill.trim();
    });
    var names = Object.keys(answers).filter(function (name) { return H.byName[name] && H.byName[name].editable; });
    var notHere = Object.keys(answers).filter(function (name) { return names.indexOf(name) < 0; });
    var rows = T.entries.filter(function (e) { return e.data; }), replaced = 0, shared = {};
    rows.forEach(function (entry) {
      T.typed[entry.uuid] = T.typed[entry.uuid] || {};
      names.forEach(function (name) {
        var before = T.typed[entry.uuid][name];
        if (before && (before.rm || (String(before.raw) !== "" && String(before.raw) !== String(answers[name])))) replaced += 1;
        T.typed[entry.uuid][name] = { raw: answers[name], rm: false };
      });
      // A challan or bill number shared with a material not chosen here changes for that material too.
      chosen.forEach(function (m) {
        [m.challan, m.bill].forEach(function (name) {
          if (!name || answers[name] === undefined) return;
          phase.materials.forEach(function (other) {
            if (!q.materials[other.label] && (other.challan === name || other.bill === name) && entry.data.values[other.date]) {
              (shared[name] = shared[name] || {})[other.label] = true;
            }
          });
        });
      });
    });
    if (T.mode === "grid") { names.forEach(function (name) { if (T.chosen.indexOf(name) < 0) T.chosen.push(name); }); saveChosen(); }
    var notes = ["Filled in for " + plural(rows.length, "household", "households") + ": " + chosen.map(function (m) { return m.label; }).join(", ") + "."];
    if (replaced) notes.push("This replaced " + plural(replaced, "answer", "answers") + " you had typed.");
    if (notHere.length) notes.push("Not filled (correct these in the app): " + notHere.join(", ") + ".");
    Object.keys(shared).forEach(function (name) {
      notes.push("“" + name + "” is also the number for " + Object.keys(shared[name]).join(", ") + " in some entries: it changes for them too.");
    });
    if (chosen.some(function (m) { return m.vendor_named; })) notes.push("The app also needs each material's vendor; the review warns where one is missing.");
    q.note = notes.join(" ") + " Check the highlighted answers below, then review.";
    renderTracking();
  }
  function remember(element) {
    var $el = $(element), uuid = String($el.data("uuid")), name = String($el.data("q"));
    T.typed[uuid] = T.typed[uuid] || {};
    var state = T.typed[uuid][name] || { raw: "", rm: false };
    if ($el.hasClass("sd-rm")) state.rm = element.checked;
    else if ($el.hasClass("sd-in-multi")) {
      state.raw = $("#sd-track-body .sd-in-multi").filter(function () { return String($(this).data("uuid")) === uuid && String($(this).data("q")) === name && this.checked; })
        .map(function () { return this.value; }).get();
    } else state.raw = $el.val();
    T.typed[uuid][name] = state;
  }
  function isoDay(text) {
    /* DD-MM-YYYY (or YYYY-MM-DD) to YYYY-MM-DD; "" for anything that is not a real day, such as 31-02-2026 */
    var m = /^(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4})$/.exec(text), y, mo, d;
    if (m) { y = +m[3]; mo = +m[2]; d = +m[1]; }
    else if ((m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text))) { y = +m[1]; mo = +m[2]; d = +m[3]; }
    else return "";
    var day = new Date(Date.UTC(y, mo - 1, d));
    if (day.getUTCFullYear() !== y || day.getUTCMonth() !== mo - 1 || day.getUTCDate() !== d) return "";
    return day.toISOString().slice(0, 10);
  }
  function typeInto(uuid, q, text) {
    /* true when the text was understood (or empty); false when the cell is left as it was */
    text = String(text).trim();
    if (!text) return true;
    var raw = text;
    if (q.type === "Date") { raw = isoDay(text); if (!raw) return false; }
    if (q.type === "Numeric" && (text === "" || !isFinite(Number(text)))) return false;
    if (q.type === "Coded") {
      var parts = q.multi ? text.split(/\s*[;,]\s*/) : [text], found = [];
      parts.forEach(function (part) { q.answers.forEach(function (a) { if (a.toLowerCase() === part.toLowerCase()) found.push(a); }); });
      if (found.length !== parts.length) return false;       // not an answer of the form: the cell stays as it was
      raw = q.multi ? found : found[0];
    }
    T.typed[uuid] = T.typed[uuid] || {};
    T.typed[uuid][q.name] = { raw: raw, rm: false };
    return true;
  }
  /* A typed or ticked answer updates its own cell in place. The panel is not re-drawn, so the next click lands. */
  function showCell(element) {
    var $el = $(element), uuid = String($el.data("uuid")), name = String($el.data("q")), q = H.byName[name];
    var entry = T.entries.filter(function (e) { return e.uuid === uuid; })[0];
    if (!q || !entry || !entry.data) return;
    var cur = entry.data.values[name], state = typedOf(uuid, name), changed = !!decide(q, cur, state);
    var $box = T.mode === "grid" ? $el.closest("td") : $el.closest(".sd-q");
    $box.toggleClass("is-changed", changed);
    $el.closest(".sd-w").toggleClass("is-removed", !!(state && state.rm));
    if ($el.hasClass("sd-in-multi")) $el.closest(".sd-choice").toggleClass("is-on", element.checked);
    if (q.type === "Date") $el.siblings(".sd-dayshown").text(dayText($el.val()));
    if (T.mode !== "grid") $box.find(".sd-was-slot").html(wasText(q, cur, state));
  }
  $("#sd-track-body").on("input change", ".sd-in, .sd-rm", function () {
    remember(this);
    if ($(this).data("uuid") === "fill") return;
    showCell(this);
    trackSummary();
  }).on("paste", ".sd-in", function (event) {
    var text = (event.originalEvent.clipboardData || window.clipboardData).getData("text");
    var uuid = String($(this).data("uuid")), q = H.byName[String($(this).data("q"))];
    var block = /[\t\n]/.test(text.replace(/\s+$/, ""));
    if (!block) {
      // one value into a date box: a browser's date box takes no pasted text, so it is read here
      if (q && q.type === "Date") {
        event.preventDefault();
        if (!typeInto(uuid, q, text)) T.pasteNote = "“" + text.trim() + "” is not a day. Write it as DD-MM-YYYY.";
        else T.pasteNote = "";
        renderTracking();
      }
      return;
    }
    if (T.mode !== "grid") return;
    event.preventDefault();
    var startCol = T.chosen.indexOf(String($(this).data("q"))), lines = text.replace(/\r/g, "").replace(/\n+$/, "").split("\n");
    if (uuid === "fill") {      // the "fill every row" line takes one line of values, one per column
      if (lines.length > 1) { T.pasteNote = "Paste a block into a house's row; the fill line takes one line."; renderTracking(); return; }
    }
    var startRow = uuid === "fill" ? 0 : T.entries.map(function (e) { return e.uuid; }).indexOf(uuid);
    if (startRow < 0 || startCol < 0) return;
    var skipped = [];
    lines.forEach(function (line, r) {
      line.split("\t").forEach(function (cell, c) {
        var entry = uuid === "fill" ? { uuid: "fill", data: true } : T.entries[startRow + r], target = H.byName[T.chosen[startCol + c]];
        if (!String(cell).trim()) return;
        if (!(entry && entry.data && target) || !typeInto(entry.uuid, target, cell)) skipped.push(String(cell).trim());
      });
    });
    T.pasteNote = skipped.length ? plural(skipped.length, "pasted cell was", "pasted cells were") + " not understood and left as they were: " +
      skipped.slice(0, 6).map(function (cell) { return "“" + cell + "”"; }).join(", ") + (skipped.length > 6 ? " …" : "") +
      ". A date is DD-MM-YYYY, a number is digits, a choice is one of the form's answers; cells beyond the grid are left out." : "";
    renderTracking();
  }).on("change", "#sd-grid-add", function () {
    if (!this.value) return;
    T.chosen.push(this.value);
    saveChosen();
    renderTracking();
  }).on("click", ".sd-grid-drop", function () {
    var name = String($(this).data("q"));
    T.chosen = T.chosen.filter(function (n) { return n !== name; });
    Object.keys(T.typed).forEach(function (uuid) { delete T.typed[uuid][name]; });
    saveChosen();
    renderTracking();
  }).on("click", ".sd-grid-fill", function () {
    var name = String($(this).data("q")), state = typedOf("fill", name);
    if (!state || (Array.isArray(state.raw) ? !state.raw.length : !String(state.raw).trim())) return;
    T.entries.forEach(function (entry) { if (entry.data) T.typed[entry.uuid][name] = { raw: Array.isArray(state.raw) ? state.raw.slice() : state.raw, rm: false }; else typedOf(entry.uuid, name); });
    renderTracking();
  }).on("input", "#sd-entry-note", function () { T.noteText = this.value; })
    .on("click", "#sd-entry-note-add", function () {
    var entry = T.entries[0], text = String($("#sd-entry-note").val()).trim();
    if (!text || !entry.data || T.noting) return;
    T.noting = true; busy($(this), "Adding…");
    postJSON(urls.note_add, { household_uuid: entry.data.household.uuid, household_number: entry.data.household.number, text: text, record_uuid: entry.uuid })
      .always(function () { T.noting = false; })
      .done(function () { T.noteText = ""; T.noteError = ""; loadEntryNotes(entry); S.loaded.notes = false; })
      .fail(function (xhr) { T.noteError = "The note was not added: " + message(xhr, true); renderTracking(); });
  }).on("click", ".sd-entry-pick", function () {
    var uuid = String($(this).data("uuid"));
    if (T.entries[0] && T.entries[0].uuid === uuid) return;
    if (trackItems().length && !window.confirm("Open another entry? The corrections typed here are kept on this computer until you discard them.")) return;
    openTracking([uuid], "one", false, T.kind, T.row);
  });
  $("#sd-track-body").on("input change", "#sd-olddate-days", function () {
    var entry = T.entries[0], count = oldDays(this.value);
    T.oldDays = this.value;
    $("#sd-olddate-until").text(oldUntilText(entry && entry.data ? entry.data.today : "", count));
    $("#sd-olddate-allow").prop("disabled", !count);
  }).on("click", "#sd-olddate-allow", function () {
    var entry = T.entries[0], count = oldDays(T.oldDays === undefined ? config.old_date["default"] : T.oldDays);
    if (!count || !entry || !entry.data) return;
    var wanted = { set: {} };
    wanted.set[config.old_date.flag] = addDays(entry.data.today, count);
    startOldDate(wanted, $(this));
  }).on("click", "#sd-olddate-end", function () {
    startOldDate({ clear: [config.old_date.flag] }, $(this));
  });
  $("#sd-track-body").on("change", "#sd-quick-phase", function () { T.quick.phase = Number(this.value); T.quick.materials = {}; T.quick.note = ""; renderTracking(); })
    .on("change", ".sd-quick-material", function () { T.quick.materials[this.value] = this.checked; $(this).closest(".sd-choice").toggleClass("is-on", this.checked); })
    .on("input change", "#sd-quick-date, #sd-quick-challan, #sd-quick-bill", function () { T.quick[this.id.replace("sd-quick-", "")] = this.value; })
    .on("click", "#sd-quick-apply", quickApply)
    .on("click", ".sd-formtab", function () {
      var kind = String($(this).data("kind"));
      if (kind === T.kind) return;
      if (trackItems().length && !window.confirm("Switch form without saving? The corrections typed here will be lost.")) return;
      openTracking([T.row.forms[kind]], "one", true, kind, T.row);
    });
  $("#sd-track-close").on("click", function () {
    if (trackItems().length && !window.confirm("Close without saving? The corrections typed here will be lost.")) return;
    closeTracking(false);
  });
  $("#sd-track-discard").on("click", function () {
    if (!window.confirm("Discard the corrections typed here? Nothing has been sent to AVNI.")) return;
    T.entries.forEach(function (entry) { dropTrackDraft(T.kind, entry.uuid); delete entry.restored; });
    T.typed = {}; renderTracking();
  });
  $("#sd-track-review").on("click", function () {
    if (S.reviewing) return;
    var items = trackItems();
    if (!items.length) return;
    busy($(this), "Reading from AVNI…");
    startReview(T.kind, items, {
      done: function () { closeTracking(false); H.ticked = {}; S.loaded.households = false; S.loaded.changes = false; if (S.tab === "households") loadHouseholds(); },
      reopen: function () {
        // what failed keeps what was typed for it; what was saved is read again fresh
        var uuids = T.entries.map(function (e) { return e.uuid; }), mode = T.mode, kept = {};
        T.entries.forEach(function (e) { if (!e.saved && T.typed[e.uuid]) kept[e.uuid] = T.typed[e.uuid]; });
        openTracking(uuids, mode, false, T.kind, T.row, kept);
      },
    }).always(trackSummary);
  });

  /* ---- undo, opened from the change log ------------------------------------------------------------ */
  function openUndo(recordId) {
    var back = function () { window.location.href = urls.changes; };
    S.review = { source: "", done: back, reopen: back, undo: true };
    S.reasonPrefix = "Undo of change #" + recordId + ": ";
    $("#sd-review-title").text("Reading from AVNI…"); $("#sd-review-body").html(skeletonBlocks(1)); $("#sd-review-foot").empty(); $("#sd-review-panel").prop("hidden", false);
    postJSON(urls.revert.replace("/0/", "/" + encodeURIComponent(recordId) + "/")).done(function (data) {
      S.review.source = data.source;
      S.reasonPrefix = "Undo of change #" + data.undo_of + ": ";
      renderReview(data);
      if (data.token) { $("#sd-category").val("undo"); updateSave(); }
    }).fail(function (xhr) { renderReview({ token: null, records: [], failure: message(xhr, true) }); });
  }

  /* ---- start ----------------------------------------------------------------------------------- */
  var opening = readUrl();
  var undo = new URLSearchParams(window.location.search).get("undo");
  if (undo) { writeUrl([], false); openUndo(undo); }
  Object.keys(FILTER_IDS).forEach(function (key) { $(FILTER_IDS[key]).val(S.filters[key]); });
  Object.keys(HFILTER_IDS).forEach(function (key) { $(HFILTER_IDS[key]).val(H.filters[key]); });
  showCycle();
  openMoreIfUsed();
  showTab(S.tab);
  loadChallans().always(function () {
    if (opening.length) openEditor(opening, false);
    if (S.house) openHouse(S.house, S.form, false);
    if (S.loaded.households) renderHouseholds();       // the ✔ / ✖ marks need the challans
  });
  getJSON(urls.notes, { status: "open" }).done(function (data) { $("#sd-count-notes").text(data.open || ""); });
})(jQuery);
