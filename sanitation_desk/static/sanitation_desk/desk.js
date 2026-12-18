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
  function message(xhr) {
    if (xhr && xhr.responseJSON && xhr.responseJSON.error) return xhr.responseJSON.error;
    if (xhr && xhr.status === 403) return "You do not have access to this.";
    if (xhr && xhr.status === 0) return "The server could not be reached. Check the connection and try again.";
    return "Something went wrong (" + (xhr ? xhr.status : "no answer") + "). Nothing was changed.";
  }
  function getJSON(url, data) {
    return $.ajax({ url: url, data: data, dataType: "json", headers: { "X-Requested-With": "XMLHttpRequest" } });
  }
  function postJSON(url, body) {
    return $.ajax({ url: url, method: "POST", data: JSON.stringify(body || {}), contentType: "application/json", dataType: "json" });
  }
  function plural(count, one, many) { return count + " " + (count === 1 ? one : many); }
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

  var $page = $("#sd-slum");
  if (!$page.length) return;
  try { window.localStorage.setItem("sd-last-slum", JSON.stringify(config.slum)); } catch (e) { /* private mode */ }

  /* ---- slum page state --------------------------------------------------------------------- */
  var S = { rows: [], byUuid: {}, ticked: {}, cards: [], tab: "challans", loaded: {}, filters: { q: "", phase: "", flag: "", from: "", to: "" } };
  var FILTER_IDS = { q: "#sd-q", phase: "#sd-phase", flag: "#sd-flag", from: "#sd-from", to: "#sd-to" };
  var H = { rows: [], byUuid: {}, forms: {}, order: [], questions: [], byName: {}, phases: [], ticked: {}, filters: { hq: "", hstatus: "", hphase: "", hflag: "" } };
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
    $("#sd-challan-rows").html(skeletonRows(8, 6));
    return getJSON(urls.challans).done(function (data) {
      S.rows = data.rows;
      S.byUuid = {};
      data.rows.forEach(function (row) { S.byUuid[row.uuid] = row; });
      S.missing = data.missing || [];
      $("#sd-count-challans").text(data.rows.length);
      showSync(data.sync);
      $("#sd-copy-synced").text(data.copy_synced || "never");
      $("#sd-rule-notice").text(data.rule_notice || "").prop("hidden", !data.rule_notice);
      var phases = {};
      data.rows.forEach(function (row) { if (row.phase) phases[row.phase] = 1; });
      $("#sd-phase").html('<option value="">All phases</option>' + config.phases.filter(function (p) { return phases[p]; })
        .map(function (p) { return '<option value="' + esc(p) + '">' + esc(p) + "</option>"; }).join("")).val(S.filters.phase);
      renderChallans();
      renderMissing();
    }).fail(function (xhr) {
      $("#sd-challan-rows").html('<tr><td colspan="8"><div class="sd-error">' + esc(message(xhr)) + "</div></td></tr>");
    });
  }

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
      var named = row.households.filter(function (h) { return h.known; }), unnamed = row.households.length - named.length;
      var houses = named.slice(0, 8).map(function (h) { return esc(h.number); }).join(", ") + (named.length > 8 ? " …" : "") +
        (unnamed ? (named.length ? " + " : "") + unnamed + " registered since the last sync" : "");
      return '<tr class="sd-click' + (S.ticked[row.uuid] ? " is-ticked" : "") + '" data-uuid="' + esc(row.uuid) + '">' +
        '<td class="sd-tick"><input type="checkbox" class="sd-tick-one" aria-label="Tick challan ' + esc(row.number) + '"' + (S.ticked[row.uuid] ? " checked" : "") + "></td>" +
        "<td><strong>" + esc(row.number || "(no number)") + "</strong></td><td class=\"sd-nowrap\">" + esc(row.day_shown) + "</td><td class=\"sd-nowrap\">" + esc(row.phase) + "</td>" +
        "<td>" + (row.materials.length ? esc(row.materials.join(", ")) : '<span class="sd-muted">—</span>') + "</td>" +
        "<td><strong>" + row.households.length + '</strong> <span class="sd-muted">' + houses + "</span></td>" +
        "<td>" + row.flags.map(function (flag) { return '<span class="sd-flag">' + esc(flag) + "</span>"; }).join("") +
          (row.attention || []).slice(0, 3).map(function (a) { return '<div class="sd-why"><strong>' + esc(a.number) + "</strong> " + esc(a.reason) + "</div>"; }).join("") +
          ((row.attention || []).length > 3 ? '<div class="sd-why">and ' + (row.attention.length - 3) + " more, shown when you open the challan</div>" : "") + "</td>" +
        "<td class=\"sd-nowrap\">" + esc(row.modified_shown) + '<div class="sd-muted">' + esc(row.modified_by) + "</div></td></tr>";
    }).join("");
    $("#sd-challan-rows").html(html || '<tr><td colspan="8" class="sd-muted">' +
      (S.rows.length ? (window.SDMatch.searchKeys(S.filters.q).length ? "No challan or house numbered " + esc(window.SDMatch.searchKeys(S.filters.q).join(", ")) + " in this slum" +
        (S.filters.phase || S.filters.flag || S.filters.from || S.filters.to ? " with these filters" : "") + "." : "No challan matches these filters.") : "No challan is registered in AVNI for this slum.") + "</td></tr>");
    var count = Object.keys(S.ticked).length;
    $("#sd-edit-ticked").prop("disabled", !count).text("Edit ticked (" + count + ")");
  }

  Object.keys(FILTER_IDS).forEach(function (key) {
    $(FILTER_IDS[key]).on("input change", function () { S.filters[key] = $(this).val(); renderChallans(); writeUrl(openUuids(), false); });
  });
  $("#sd-clear").on("click", function () {
    Object.keys(FILTER_IDS).forEach(function (key) { S.filters[key] = ""; $(FILTER_IDS[key]).val(""); });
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
    var failed = 0;
    busy($(".sd-syncnow"), "Syncing…");
    $("#sd-challans, #sd-households").addClass("is-refreshing");
    $(".sd-syncinfo").text("Reading challans from AVNI (1 of 5)…");
    var finish = function (text) {
      S.loaded = {};
      loadChallans().always(function () {
        if (S.tab === "households") loadHouseholds(); else if (S.tab !== "challans") showTab(S.tab);
        idle($(".sd-syncnow"), "Sync now from AVNI");
        $("#sd-challans, #sd-households").removeClass("is-refreshing");
        if (text) $(".sd-syncinfo").text(text);
      });
    };
    var step = function (key) {
      postJSON(urls.sync, { step: key }).done(function (data) {
        failed += data.failed;
        if (data.next) { $(".sd-syncinfo").text("Reading " + data.next_label + " from AVNI (" + (data.position + 1) + " of " + data.steps + ")…"); step(data.next); }
        else finish(failed ? "Synced, but " + plural(failed, "record", "records") + " could not be read. Sync again in a minute." : "");
      }).fail(function (xhr) { finish("The sync stopped: " + message(xhr) + " What was read before that is kept."); });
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
    }).join("") + (rows.length > 60 ? '<p class="ac-note">' + (rows.length - 60) + " more not shown.</p>" : ""));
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
      if (isDirty(card)) window.sessionStorage.setItem(draftKey(card.uuid), JSON.stringify({ base: card.data.modified, at: new Date().toLocaleTimeString(), w: card.w }));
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
    S.cards = uuids.map(function (uuid) { return { uuid: uuid, data: null, error: "" }; });
    $("#sd-editor").prop("hidden", false);
    setStep("#sd-editor", 0);
    $("#sd-editor-title").text(uuids.length === 1 ? "Challan" : plural(uuids.length, "challan", "challans") + " edited together");
    if (push) writeUrl(uuids, true);
    renderEditor();
    S.cards.forEach(function (card) { loadCard(card, prefill && prefill[card.uuid]); });
  }
  function closeEditor(fromHistory) {
    if (S.saving) return;
    S.cards = [];
    $("#sd-editor, #sd-review-panel").prop("hidden", true);
    if (!fromHistory) writeUrl([], true);
  }

  function loadCard(card, prefill) {
    getJSON(urls.challan.replace("UUID", encodeURIComponent(card.uuid))).done(function (data) {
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
        if (draft && draft.base === card.data.modified) { card.w = draft.w; card.restored = "Your unsaved changes from " + draft.at + " were restored."; }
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
      .fail(function (xhr) { card.reading = false; card.restored = message(xhr); renderEditor(); });
  });
  function loadCardNotes(card) {
    var ids = card.data.households.map(function (h) { return h.uuid; }).concat(card.w.add.map(function (h) { return h.uuid; }));
    if (!ids.length) return;
    getJSON(urls.notes, { household: ids.join(","), status: "open" }).done(function (data) { card.notes = data.notes; renderEditor(); });
  }
  function addHousehold(card, household) {
    if (card.w.remove[household.uuid]) { delete card.w.remove[household.uuid]; return; }
    var known = card.data.households.concat(card.w.add).some(function (h) { return h.uuid === household.uuid; });
    if (!known) card.w.add.push({ uuid: household.uuid, number: household.number });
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
    if (card.error) return '<div class="sd-card"><div class="sd-error">' + esc(card.error) + "</div></div>";
    if (!card.data) return skeletonCard(4);
    var d = card.data, w = card.w, added = {};
    w.add.forEach(function (h) { added[h.uuid] = 1; });
    var was = function (changed, old) { return changed ? '<span class="sd-was">was ' + esc(old || "empty") + "</span>" : ""; };
    var materials = config.materials[w.phase];
    var chips = d.households.map(function (h) {
      var gone = w.remove[h.uuid];
      return '<span class="sd-chip' + (gone ? " is-gone" : "") + (h.known ? "" : " is-unknown") + (h.reason ? " is-warn" : "") + '"' +
        (h.reason ? ' title="' + esc(h.reason) + '"' : "") + ">" + (h.reason ? "⚠ " : "") + esc(h.number) +
        '<button type="button" class="sd-chip-toggle" data-uuid="' + esc(h.uuid) + '">' + (gone ? "keep" : "remove") + "</button></span>";
    }).concat(w.add.map(function (h) {
      return '<span class="sd-chip is-new">+ ' + esc(h.number) + '<button type="button" class="sd-chip-drop" data-uuid="' + esc(h.uuid) + '">undo</button></span>';
    })).join("");
    var candidates = card.candidates || { fits: [], attention: [], ready: false };
    var notes = (card.notes || []).map(function (n) { return "<li><strong>" + esc(n.household_number) + "</strong>: " + esc(n.text) + ' <span class="sd-muted">' + esc(n.author) + ", " + esc(n.when) + "</span></li>"; }).join("");
    var history = (card.history || []).map(function (h) { return '<li><a href="' + esc(h.url) + '">' + esc(h.when) + "</a> " + esc(h.who) + ": " + esc(h.reason) + ' <span class="sd-muted">' + esc(h.result) + "</span></li>"; }).join("");
    return '<div class="sd-card" data-card="' + index + '">' +
      '<div class="sd-card-head"><h3>Challan ' + esc(d.number || "(no number)") + '</h3><span class="sd-muted">' + esc(d.phase) + " · delivered " + esc(d.day_shown) +
      " · last changed in AVNI " + esc(d.modified_shown) + " " + esc(d.modified_by) + " · " + plural(d.photos, "photo", "photos") + " (view only)</span>" + latestButton("sd-card-latest", card.uuid, card.readAt, card.reading) + "</div>" +
      (card.busy ? '<div class="sd-error">' + esc(card.busy) + " is saving this challan right now.</div>" : "") +
      (card.restored ? '<div class="ac-result ac-result--warn">' + esc(card.restored) + "</div>" : "") +
      d.flags.map(function (flag) { return '<span class="sd-flag">' + esc(flag) + "</span>"; }).join("") +
      '<div class="sd-form">' +
      '<label for="sd-number-' + index + '">Challan number</label><div><input class="ph-input" id="sd-number-' + index + '" data-field="number" value="' + esc(w.number) + '">' + was(w.number.trim() !== d.number, d.number) + "</div>" +
      '<label for="sd-date-' + index + '">Delivery date</label><div><input type="date" class="ph-input" id="sd-date-' + index + '" data-field="date" value="' + esc(w.date) + '">' + was(w.date !== (d.day || ""), d.day_shown) + "</div>" +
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
        (card.copySynced ? " (synced " + esc(card.copySynced) + ")" : "") + ". Correct the household's tracking entry on the Households tab, or take it off this challan.</p></div>" : "") +
      '<div class="sd-section">Add households</div>' +
      '<div class="sd-paste"><input class="ph-input sd-grow" data-field="paste" placeholder="Type or paste house numbers: 0583, 0584, 12A"><button type="button" class="ph-btn sd-paste-go">Add these</button></div>' +
      (card.pasteNote ? '<div class="ac-result ac-result--warn">' + esc(card.pasteNote) + "</div>" : "") +
      (candidates.ready === false ? '<p class="ac-note">Choose the phase, the materials and the date to see which households fit.</p>' :
        '<div class="sd-two">' + pickList("Fits this challan", candidates.fits, added, "fits") + pickList("Needs attention", candidates.attention, added, "attention") + "</div>" +
        '<p class="ac-note">From the web app\'s copy of AVNI' + (card.copySynced ? ", synced " + esc(card.copySynced) : "") + ". The households you add are read from AVNI again before the review.</p>") +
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
    renderSummary();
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
    $("#sd-review").removeClass("sd-busy").prop("disabled", !parts.length || !config.can_save).text(config.can_save ? "Review changes" : "You can read, not save");
    $("#sd-discard").prop("disabled", !parts.length);
  }

  var candidateTimer = null;
  function refreshCandidates(card) {
    window.clearTimeout(candidateTimer);
    candidateTimer = window.setTimeout(function () {
      var params = { phase: card.w.phase, date: card.w.date };
      if (config.materials[card.w.phase]) params.materials = card.w.materials.join("|");
      getJSON(urls.candidates.replace("UUID", encodeURIComponent(card.uuid)), params).done(function (data) { card.candidates = data; renderEditor(); });
    }, 400);
  }
  function cardOf(element) { return S.cards[Number($(element).closest("[data-card]").data("card"))]; }

  $("#sd-editor-body").on("input", "[data-field='number']", function () { var card = cardOf(this); card.w.number = this.value; saveDraft(card); renderSummary(); })
    .on("blur", "[data-field='number']", function () { renderEditor(); })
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
        data.found.forEach(function (h) { addHousehold(card, h); });
        var notes = [];
        if (data.found.length) notes.push("Added " + data.found.map(function (h) { return h.number; }).join(", ") + ".");
        if (data.missing.length) notes.push("Not found in this slum: " + data.missing.join(", ") + ".");
        data.ambiguous.forEach(function (a) { notes.push("'" + a.text + "' matches more than one household (" + a.matches.join(", ") + "); tick the right one in the lists."); });
        card.pasteNote = notes.join(" ");
        saveDraft(card); renderEditor();
      }).fail(function (xhr) { card.pasteNote = message(xhr); renderEditor(); });
    });

  $("#sd-editor-close").on("click", function () { closeEditor(false); });
  $("#sd-discard").on("click", function () {
    if (!window.confirm("Discard the changes typed here? Nothing has been sent to AVNI.")) return;
    S.cards.forEach(function (card) { if (card.data) { card.w = freshWanted(card.data); card.pasteNote = ""; card.restored = ""; dropDraft(card.uuid); refreshCandidates(card); } });
    renderEditor();
  });
  $(document).on("keydown", function (event) {
    if (event.key !== "Escape") return;
    if (!$("#sd-review-panel").prop("hidden")) { if (!S.saving) $("#sd-review-panel").prop("hidden", true); }
    else if (!$("#sd-track").prop("hidden")) closeTracking(false);
    else if (!$("#sd-editor").prop("hidden")) closeEditor(false);
  });
  window.addEventListener("beforeunload", function (event) {
    if (dirtyCards().length || trackItems().length) { event.preventDefault(); event.returnValue = ""; }
  });
  window.addEventListener("popstate", function () {
    var open = readUrl();
    showTab(S.tab);
    if (open.length) { if (open.join() !== openUuids().join()) openEditor(open, false); }
    else closeEditor(true);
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
    var items = dirtyCards().map(function (card) { return { uuid: card.uuid, seen: card.data.modified, wanted: wantedOf(card) }; });
    if (!items.length) return;
    busy($(this), "Reading from AVNI…");
    startReview("challan", items, {
      done: function () { closeEditor(false); S.ticked = {}; S.loaded = {}; loadChallans(); },
      reopen: function () { var open = openUuids(); openEditor(open, false); },
    }).always(function () { renderSummary(); });
  });

  function startReview(source, items, after) {
    /* More records than one save takes are reviewed in batches and shown as one review; each batch is its own
       logged change with the same reason. */
    S.review = { source: source, done: after.done, reopen: after.reopen };
    $("#sd-review-title").text("Reading from AVNI…"); $("#sd-review-body").html(skeletonBlocks(Math.min(items.length, 3)));
    $("#sd-review-foot").empty(); $("#sd-review-panel").prop("hidden", false);
    var size = config.inline_limit, chunks = [], finished = $.Deferred();
    var merged = { tokens: [], batches: [], records: [], dry_run: false, rule_notice: "", at: Date.now() };
    for (var at = 0; at < items.length; at += size) chunks.push(items.slice(at, at + size));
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
      }).fail(function (xhr) { renderReview({ token: null, tokens: [], records: [], failure: message(xhr) }); finished.resolve(); });
    };
    next(0);
    return finished.promise();
  }

  function renderReview(data) {
    S.preview = data;
    var changing = data.records.filter(function (r) { return !r.empty; });
    var hasErrors = data.records.some(function (r) { return r.errors.length; });
    $("#sd-review-title").text(data.failure ? "This could not be reviewed" : hasErrors ? "Fix these first" :
      !data.token ? "Nothing would change" : "Review: " + plural(changing.length, "record", "records") + " will change in AVNI");
    var html = data.failure ? '<div class="sd-error">' + esc(data.failure) + "</div>" : "";
    if (data.rule_notice) html += '<div class="sd-warning">' + esc(data.rule_notice) + "</div>";
    if (data.undo_of) html += '<p class="ac-note">This undoes change #' + esc(data.undo_of) + " (" + esc(data.label) + "). It is saved and logged as a new change.</p>";
    if (data.tokens && data.tokens.length > 1) html += '<p class="ac-note">These are saved in ' + data.tokens.length + " batches of up to " + config.inline_limit + ", one after the other. Each batch is checked and logged on its own.</p>";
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
        '<textarea class="ph-input" id="sd-reason" placeholder="Say what was wrong and how you know (at least ' + config.min_reason + ' characters). This is kept in the change log with your name."></textarea>' +
        '<label class="ph-label" for="sd-note">Note for the team on the households touched (optional)</label><input class="ph-input" id="sd-note">' +
        '<div class="sd-error" id="sd-save-error" hidden></div></div>';
    }
    $("#sd-review-body").html(html);
    $("#sd-review-foot").html('<span class="sd-grow"></span><button type="button" class="ph-btn" id="sd-review-back">Back to editing</button>' +
      (data.token ? '<button type="button" class="ph-btn ph-btn--primary" id="sd-save" disabled>' + (data.dry_run ? "Dry run: check " : "Save ") +
        plural(changing.length, "record", "records") + (data.dry_run ? "" : " to AVNI") + "</button>" : ""));
    $("#sd-review-panel").prop("hidden", false);
    setStep("#sd-review-panel", 1); setStep("#sd-editor", 1); setStep("#sd-track", 1);
    updateSave();
  }
  function updateSave() {
    var ready = $(".sd-ack").length === $(".sd-ack:checked").length && $("#sd-category").val() &&
      String($("#sd-reason").val() || "").trim().length >= config.min_reason;
    $("#sd-save").prop("disabled", !ready);
  }
  $("#sd-review-panel").on("change input", ".sd-ack, #sd-category, #sd-reason", updateSave)
    .on("click", "#sd-review-back", function () {
      if (S.saving) return;       // the remaining batches are still being sent
      $("#sd-review-panel").prop("hidden", true); setStep("#sd-editor", 0); setStep("#sd-track", 0);
    })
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
                   category: $("#sd-category").val(), reason: $("#sd-reason").val(), note: $("#sd-note").val() };
      var done = { records: [], dry_run: false, summary: [], url: urls.changes, batches: tokens.length };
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
          var known = xhr.status === 400 || xhr.status === 403 || xhr.status === 429;
          var why = known ? message(xhr) : "The save of batch " + (index + 1) + " did not answer (" + (xhr.status || "no connection") +
            "). It may or may not have gone through: its records are shown as unknown below. Open the change log before you try again.";
          if (!index && xhr.status === 400) {       // nothing was sent: the review stays usable
            $("#sd-save-error").text(why).prop("hidden", false); $("#sd-review-back").prop("disabled", false); updateSave();
            $button.text(S.preview.dry_run ? "Dry run: check again" : "Save again"); return;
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
    .on("click", "#sd-result-done", function () { $("#sd-review-panel").prop("hidden", true); S.review.done(); })
    .on("click", "#sd-result-edit", function () { $("#sd-review-panel").prop("hidden", true); S.review.reopen(); });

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
    $("#sd-review-title").text(data.dry_run ? "Dry run finished: nothing was sent to AVNI" : bad ? "Finished, with problems" : "Saved and checked");
    $("#sd-review-body").html((data.failure ? '<div class="sd-error">' + esc(data.failure) + "</div>" : "") + rows +
      (data.summary ? '<p class="ac-note">' + esc(data.summary) + "</p>" : ""));
    $("#sd-review-foot").html('<a class="ph-btn" href="' + esc(data.url) + '">See this change in the log</a><span class="sd-grow"></span>' +
      (data.dry_run ? '<button type="button" class="ph-btn" id="sd-review-back">Back to my changes</button>' :
        bad ? '<button type="button" class="ph-btn" id="sd-result-edit">Open these again</button>' : "") +
      '<button type="button" class="ph-btn ph-btn--primary" id="sd-result-done">Back to the slum</button>');
  }

  /* After a save, an open grid or entry forgets what was saved, so a second review is not judged against the old values. */
  function savedNow(records) {
    var saved = {};
    records.forEach(function (r) { if (r.record_uuid && r.status !== "dry_run" && SAVED[r.status]) saved[r.record_uuid] = true; });
    if (!T.mode || !Object.keys(saved).length) return;
    T.entries.forEach(function (entry) {
      if (!saved[entry.uuid]) return;
      delete T.typed[entry.uuid]; entry.data = null; entry.saved = true;
      getJSON(urls.entry.replace("KIND", encodeURIComponent(T.kind)).replace("UUID", encodeURIComponent(entry.uuid)))
        .done(function (data) { entry.data = data; }).fail(function (xhr) { entry.error = message(xhr); }).always(renderTracking);
    });
    S.stale = true;
  }

  /* ---- changes tab ----------------------------------------------------------------------------- */
  function loadChanges() {
    S.loaded.changes = true;
    $("#sd-change-rows").html(skeletonRows(5, 4));
    getJSON(urls.slum_changes).done(function (data) {
      $("#sd-change-rows").html(data.rows.map(function (row) {
        return '<tr><td><a href="' + esc(row.url) + '">' + esc(row.when) + "</a></td><td>" + esc(row.who) + "</td><td>" + esc(row.source) + ": " + plural(row.records, "record", "records") +
          "</td><td><strong>" + esc(row.category) + "</strong>: " + esc(row.reason) + '</td><td><span class="sd-status sd-status--' + esc(row.status) + '">' + esc(row.status_label) +
          (row.dry_run ? " (dry run)" : "") + "</span></td></tr>";
      }).join("") || '<tr><td colspan="5" class="sd-muted">No change has been made to this slum from the desk.</td></tr>');
    });
  }

  /* ---- notes tab ------------------------------------------------------------------------------- */
  function loadNotes() {
    S.loaded.notes = true;
    $("#sd-notes").html(skeletonBlocks(2));
    getJSON(urls.notes).done(function (data) {
      var open = data.notes.filter(function (n) { return n.status === "open"; }).length;
      $("#sd-count-notes").text(open || "");
      $("#sd-notes").html(data.notes.map(function (n) {
        return '<div class="sd-note' + (n.status === "done" ? " is-done" : "") + '"><div class="sd-note-body"><strong>House ' + esc(n.household_number || n.household_uuid) + "</strong> " + esc(n.text) +
          '<div class="sd-muted">' + esc(n.author) + " · " + esc(n.when) + (n.change_set ? ' · <a href="' + esc(urls.changes) + n.change_set + '/">change #' + n.change_set + "</a>" : "") + "</div></div>" +
          (n.status === "open" ? '<button type="button" class="ph-btn ph-btn--sm sd-note-done" data-id="' + n.id + '">Mark done</button>' : '<span class="sd-muted">done</span>') + "</div>";
      }).join("") || '<p class="sd-muted">No notes for this slum yet.</p>');
    });
  }
  function noteError(text) { $("#sd-note-error").text(text).prop("hidden", !text); }
  $("#sd-note-add").on("click", function () {
    var house = $("#sd-note-house").val().trim(), text = $("#sd-note-text").val().trim();
    if (!house || !text) { noteError("Enter the house number and the note."); return; }
    postJSON(urls.resolve, { text: house }).done(function (data) {
      if (data.found.length !== 1) { noteError(data.ambiguous.length ? "More than one household has this number: " + data.ambiguous[0].matches.join(", ") + "." : "No household with this number in this slum."); return; }
      postJSON(urls.note_add, { household_uuid: data.found[0].uuid, household_number: data.found[0].number, text: text }).done(function () {
        noteError(""); $("#sd-note-text").val(""); loadNotes();
      }).fail(function (xhr) { noteError(message(xhr)); });
    }).fail(function (xhr) { noteError(message(xhr)); });
  });
  $("#sd-notes").on("click", ".sd-note-done", function () {
    postJSON(urls.note_done.replace("/0/", "/" + $(this).data("id") + "/")).done(loadNotes);
  });

  /* ---- households tab ---------------------------------------------------------------------------- */
  var PHASE_COLUMNS = ["Phase 1", "Phase 2", "Phase 3 (door)", "Septic tank"];
  function covered() {
    var map = {};
    S.rows.forEach(function (row) { row.households.forEach(function (h) { map[h.uuid + "|" + row.phase] = row.number; }); });
    return map;
  }
  function loadHouseholds() {
    S.loaded.households = true;
    if (!H.rows.length) $("#sd-household-rows").html(skeletonRows(10, 8));
    return getJSON(urls.households).done(function (data) {
      H.rows = data.rows; H.forms = data.forms || {}; H.order = data.order || []; H.byUuid = {};
      data.rows.forEach(function (row) { H.byUuid[row.uuid] = row; });
      useForm(T.kind && H.forms[T.kind] ? T.kind : (H.order[0] || ""));
      $("#sd-grid-kind").html(H.order.map(function (kind) { return '<option value="' + esc(kind) + '">' + esc(H.forms[kind].label) + "</option>"; }).join(""));
      $("#sd-count-households").text(data.rows.length);
      $("#sd-hsynced").text(data.copy_synced || "never");
      var statuses = {};
      data.rows.forEach(function (row) { if (row.status) statuses[row.status] = 1; });
      $("#sd-hstatus").html('<option value="">Any status</option>' + Object.keys(statuses).sort().map(function (st) { return '<option value="' + esc(st) + '">' + esc(st) + "</option>"; }).join("")).val(H.filters.hstatus);
      $("#sd-hphase").html('<option value="">Any phase</option><option value="none">No record yet</option>' + PHASE_COLUMNS.map(function (p) { return '<option value="' + esc(p) + '">' + esc(p) + " given</option>"; }).join("")).val(H.filters.hphase);
      renderHouseholds();
    }).fail(function (xhr) { $("#sd-household-rows").html('<tr><td colspan="9"><div class="sd-error">' + esc(message(xhr)) + "</div></td></tr>"); });
  }
  function shownHouseholds() {
    var f = H.filters, keys = window.SDMatch.searchKeys(f.hq), cover = covered();
    return H.rows.filter(function (row) {
      if (!window.SDMatch.matches(keys, row.number)) return false;
      if (f.hstatus && row.status !== f.hstatus) return false;
      if (f.hphase === "none" && Object.keys(row.forms).length) return false;
      if (f.hphase && f.hphase !== "none" && row.given.indexOf(f.hphase) < 0) return false;
      if (f.hflag === "notes" && !row.notes) return false;
      if (f.hflag === "nochallan" && !row.given.some(function (p) { return !cover[row.uuid + "|" + p]; })) return false;
      return true;
    });
  }
  function renderHouseholds() {
    var rows = shownHouseholds(), cover = covered(), limit = 400;
    $("#sd-household-rows").html(rows.slice(0, limit).map(function (row) {
      var phases = PHASE_COLUMNS.map(function (p) {
        if (row.given.indexOf(p) < 0 && !row.dates[p]) return '<td class="sd-muted">—</td>';
        var number = cover[row.uuid + "|" + p];
        return '<td class="sd-nowrap">' + esc(row.dates[p] || "no date") + (number ? '<div class="sd-onchallan">on challan ' + esc(number) + "</div>" :
          '<div class="sd-nochallan">not on any challan</div>') + "</td>";
      }).join("");
      var kinds = H.order.filter(function (kind) { return row.forms[kind]; }), has = kinds.length > 0;
      return '<tr class="' + (has ? "sd-click" : "") + (H.ticked[row.uuid] ? " is-ticked" : "") + '" data-house="' + esc(row.uuid) + '">' +
        '<td class="sd-tick">' + (has ? '<input type="checkbox" class="sd-htick" aria-label="Tick house ' + esc(row.number) + '"' + (H.ticked[row.uuid] ? " checked" : "") + ">" : "") + "</td>" +
        "<td><strong>" + esc(row.number) + "</strong>" + (row.entries > 1 ? ' <span class="sd-tag">' + row.entries + " entries</span>" : "") + "</td>" +
        "<td>" + (has ? kinds.map(function (kind) { return '<span class="sd-tag">' + esc(FORM_TAGS[kind] || kind) + "</span>"; }).join(" ") : '<span class="sd-muted">none yet</span>') + "</td>" +
        "<td>" + esc(row.status) + "</td>" + phases +
        '<td class="sd-nowrap">' + esc(row.updated_shown) + "</td><td>" + (row.notes ? '<span class="sd-flag">' + row.notes + " open</span>" : "") + "</td></tr>";
    }).join("") || '<tr><td colspan="10" class="sd-muted">' + (window.SDMatch.searchKeys(H.filters.hq).length ? "No house numbered " +
      esc(window.SDMatch.searchKeys(H.filters.hq).join(", ")) + " in this slum" + (H.filters.hstatus || H.filters.hphase || H.filters.hflag ? " with these filters" : "") + "." : "No household matches these filters.") + "</td></tr>");
    $("#sd-hmore").text(rows.length > limit ? "Showing the first " + limit + " of " + rows.length + ". Narrow the filters to see the rest." : "");
    var count = Object.keys(H.ticked).length;
    $("#sd-grid-open").prop("disabled", !count).text("Edit ticked in the grid (" + count + ")");
  }
  Object.keys(HFILTER_IDS).forEach(function (key) {
    $(HFILTER_IDS[key]).on("input change", function () { H.filters[key] = $(this).val(); renderHouseholds(); writeUrl(openUuids(), false); });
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
      if (!row) return;
      var chosen = row.forms[kind] ? kind : H.order.filter(function (k) { return row.forms[k]; })[0];
      if (chosen) openTracking([row.forms[chosen]], "one", push, chosen, row);
    };
    if (H.rows.length) open(); else loadHouseholds().done(open);
  }
  $("#sd-htick-all").on("change", function () {
    var on = this.checked;
    shownHouseholds().forEach(function (row) { if (!Object.keys(row.forms).length) return; if (on) H.ticked[row.uuid] = 1; else delete H.ticked[row.uuid]; });
    renderHouseholds();
  });
  $("#sd-grid-open").on("click", function () {
    var kind = $("#sd-grid-kind").val() || H.order[0], label = H.forms[kind] ? H.forms[kind].label : kind;
    var entries = Object.keys(H.ticked).map(function (house) { return H.byUuid[house] && H.byUuid[house].forms[kind]; }).filter(Boolean);
    if (!entries.length) { window.alert("None of the ticked households has a " + label + " record. Choose another form beside the button."); return; }
    if (entries.length > config.max_records) { window.alert("At most " + config.max_records + " households can be corrected together. Untick some."); return; }
    var skipped = Object.keys(H.ticked).length - entries.length;
    if (skipped && !window.confirm(skipped + " of the ticked households have no " + label + " record and will be left out. Continue?")) return;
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
  function widget(q, cur, state, prefill, uuid) {
    var old = cur ? cur.value : null, has = old !== null && old !== undefined && old !== "";
    var raw = state ? state.raw : (prefill && has ? old : (q.multi ? [] : ""));
    var attrs = ' data-q="' + esc(q.name) + '" data-uuid="' + esc(uuid) + '" aria-label="' + esc(q.label) + '"', html;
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
      html = '<input class="ph-input sd-in" type="' + (q.type === "Date" ? "date" : q.type === "Numeric" ? "number" : "text") + '"' + (q.type === "Numeric" ? ' step="any"' : "") + attrs + ' value="' + esc(raw) + '">';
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
  function trackItems() {
    return T.entries.map(function (entry) { var wanted = wantedFor(entry); return wanted ? { uuid: entry.uuid, seen: entry.data.modified, wanted: wanted } : null; }).filter(Boolean);
  }

  function openTracking(uuids, mode, push, kind, row) {
    T.mode = mode; T.typed = {}; T.row = row || null; T.pasteNote = "";
    T.quick = { phase: 0, materials: {}, date: "", challan: "", bill: "", note: "" };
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
        getJSON(urls.entry.replace("KIND", encodeURIComponent(T.kind)).replace("UUID", encodeURIComponent(entry.uuid))).done(function (data) { entry.data = data; if (mode === "one") loadEntryNotes(entry); })
          .fail(function (xhr) { entry.error = message(xhr); }).always(function () { renderTracking(); next(index + 1); });
      };
      next(0);       // one after the other: each read is two AVNI calls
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
      }).done(function (data) { entry.data = data; entry.error = ""; }).fail(function (xhr) { entry.error = message(xhr); })
        .always(function () { next(index + 1); });
    };
    next(0);
  }
  $(document).on("click", ".sd-track-latest", latestEntries);
  function closeTracking(fromHistory) {
    if (S.saving) return;
    if (S.stale) { S.stale = false; loadHouseholds(); }
    var wasOne = T.mode === "one";
    T.mode = ""; T.entries = []; T.typed = {}; T.row = null;
    $("#sd-track").prop("hidden", true);
    if (!fromHistory && wasOne) writeUrl(openUuids(), true);
  }
  function loadEntryNotes(entry) {
    getJSON(urls.notes, { household: entry.data.household.uuid }).done(function (data) { entry.notes = data.notes; renderTracking(); });
  }

  function oneHtml(entry) {
    if (entry.error) return '<div class="sd-error">' + esc(entry.error) + "</div>";
    if (!entry.data) return skeletonCard(8);
    var d = entry.data, page = "", html = formTabs() + quickHtml(entry);
    if (d.busy) html += '<div class="sd-error">' + esc(d.busy) + " is saving this entry right now.</div>";
    if (d.voided || d.cancelled) html += '<div class="sd-error">This entry is ' + (d.voided ? "voided" : "cancelled") + " in AVNI and cannot be changed.</div>";
    H.questions.forEach(function (q) {
      if (q.page !== page) { page = q.page; html += '<div class="sd-page-title">' + esc(page) + "</div>"; }
      var cur = d.values[q.name], state = typedOf(entry.uuid, q.name), changed = q.editable && decide(q, cur, state);
      var body = q.type === "QuestionGroup" ? "" : q.editable ? widget(q, cur, state, true, entry.uuid) + (changed ? '<span class="sd-was">was ' + esc(show(cur) || "empty") + "</span>" : "") :
        '<div class="sd-readonly">' + (/Image|Video|File|Audio/.test(q.type) ? (cur ? "Photo or file on record (view only)" : "—") : esc(show(cur) || "—")) + "</div>";
      var isHidden = (d.hidden || []).indexOf(q.name) >= 0;
      html += '<div class="sd-q' + (q.parent ? " is-child" : "") + (changed ? " is-changed" : "") + '"><div class="sd-q-label">' + esc(q.label) +
        (q.mandatory ? ' <span class="sd-muted">(mandatory while shown)</span>' : "") +
        (isHidden ? ' <span class="sd-tag" title="The form\'s rules hide this question for the values this entry holds now">hidden in the app now</span>' : "") + "</div><div>" + body + "</div></div>";
    });
    var notes = (entry.notes || []).map(function (n) { return '<div class="sd-note' + (n.status === "done" ? " is-done" : "") + '"><div class="sd-note-body">' + esc(n.text) + '<div class="sd-muted">' + esc(n.author) + " · " + esc(n.when) + "</div></div></div>"; }).join("");
    html += '<div class="sd-page-title">Notes for house ' + esc(d.household.number) + '</div><div class="sd-note-form"><input class="ph-input sd-grow" id="sd-entry-note" placeholder="Write a note for the team about this household"><button type="button" class="ph-btn" id="sd-entry-note-add">Add note</button></div>' + (notes || '<p class="sd-muted">No notes yet.</p>');
    var history = (d.history || []).map(function (h) { return '<li><a href="' + esc(h.url) + '">' + esc(h.when) + "</a> " + esc(h.who) + ": " + esc(h.reason) + ' <span class="sd-muted">' + esc(h.result) + "</span></li>"; }).join("");
    if (history) html += '<div class="sd-page-title">Earlier desk changes to this entry</div><ul class="sd-warnings">' + history + "</ul>";
    return html;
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
      html += "<tr><td>" + (entry.data ? esc(entry.data.household.number) : entry.error ? "" : bar(60)) + (entry.error ? '<div class="sd-error">' + esc(entry.error) + "</div>" : "") + "</td>";
      qs.forEach(function (q) {
        if (!entry.data) { html += "<td>" + (entry.error ? "" : bar(WIDTHS[html.length % WIDTHS.length])) + "</td>"; return; }
        var cur = entry.data.values[q.name], state = typedOf(entry.uuid, q.name);
        html += '<td class="' + (decide(q, cur, state) ? "is-changed" : "") + '"><div class="sd-now" title="' + esc(show(cur)) + '">now: ' + esc(show(cur) || "—") + "</div>" + widget(q, cur, state, q.type === "Coded" && q.multi, entry.uuid) + "</td>";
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
    if (key) $("#sd-track-body .sd-in").filter(function () { return $(this).data("uuid") + "|" + $(this).data("q") === key; }).first().trigger("focus");
    trackSummary();
  }
  function trackSummary() {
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
    var m = /^(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4})$/.exec(text);
    return m ? m[3] + "-" + ("0" + m[2]).slice(-2) + "-" + ("0" + m[1]).slice(-2) : text;
  }
  function typeInto(uuid, q, text) {
    /* true when the text was understood (or empty); false when the cell is left as it was */
    text = String(text).trim();
    if (!text) return true;
    var raw = text;
    if (q.type === "Date") { raw = isoDay(text); if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return false; }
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
  $("#sd-track-body").on("input change", ".sd-in, .sd-rm", function (event) {
    remember(this);
    if ($(this).data("uuid") === "fill") return;
    if (event.type === "change") renderTracking(); else trackSummary();
  }).on("paste", ".sd-in", function (event) {
    var text = (event.originalEvent.clipboardData || window.clipboardData).getData("text");
    if (T.mode !== "grid" || !/[\t\n]/.test(text.replace(/\s+$/, ""))) return;
    event.preventDefault();
    var startRow = T.entries.map(function (e) { return e.uuid; }).indexOf(String($(this).data("uuid"))), startCol = T.chosen.indexOf(String($(this).data("q")));
    if (startRow < 0 || startCol < 0) return;
    var skipped = 0;
    text.replace(/\r/g, "").replace(/\n+$/, "").split("\n").forEach(function (line, r) {
      line.split("\t").forEach(function (cell, c) {
        var entry = T.entries[startRow + r], q = H.byName[T.chosen[startCol + c]];
        if (!String(cell).trim()) return;
        if (!(entry && entry.data && q) || !typeInto(entry.uuid, q, cell)) skipped += 1;
      });
    });
    T.pasteNote = skipped ? plural(skipped, "pasted cell was", "pasted cells were") + " not understood (not a date, a number or an answer of the form, or outside the grid) and left as they were." : "";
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
  }).on("click", "#sd-entry-note-add", function () {
    var entry = T.entries[0], text = String($("#sd-entry-note").val()).trim();
    if (!text || !entry.data) return;
    postJSON(urls.note_add, { household_uuid: entry.data.household.uuid, household_number: entry.data.household.number, text: text, record_uuid: entry.uuid })
      .done(function () { loadEntryNotes(entry); S.loaded.notes = false; });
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
    T.typed = {}; renderTracking();
  });
  $("#sd-track-review").on("click", function () {
    var items = trackItems();
    if (!items.length) return;
    busy($(this), "Reading from AVNI…");
    startReview(T.kind, items, {
      done: function () { closeTracking(false); H.ticked = {}; S.loaded.households = false; S.loaded.changes = false; if (S.tab === "households") loadHouseholds(); },
      reopen: function () { var uuids = T.entries.map(function (e) { return e.uuid; }), mode = T.mode; openTracking(uuids, mode, false, T.kind, T.row); },
    }).always(trackSummary);
  });

  /* ---- undo, opened from the change log ------------------------------------------------------------ */
  function openUndo(recordId) {
    var back = function () { window.location.href = urls.changes; };
    S.review = { source: "", done: back, reopen: back };
    $("#sd-review-title").text("Reading from AVNI…"); $("#sd-review-body").html(skeletonBlocks(1)); $("#sd-review-foot").empty(); $("#sd-review-panel").prop("hidden", false);
    postJSON(urls.revert.replace("/0/", "/" + encodeURIComponent(recordId) + "/")).done(function (data) {
      S.review.source = data.source;
      renderReview(data);
      if (data.token) { $("#sd-category").val("undo"); $("#sd-reason").val("Undo of change #" + data.undo_of + ": "); updateSave(); }
    }).fail(function (xhr) { renderReview({ token: null, records: [], failure: message(xhr) }); });
  }

  /* ---- start ----------------------------------------------------------------------------------- */
  var opening = readUrl();
  var undo = new URLSearchParams(window.location.search).get("undo");
  if (undo) { writeUrl([], false); openUndo(undo); }
  Object.keys(FILTER_IDS).forEach(function (key) { $(FILTER_IDS[key]).val(S.filters[key]); });
  Object.keys(HFILTER_IDS).forEach(function (key) { $(HFILTER_IDS[key]).val(H.filters[key]); });
  openMoreIfUsed();
  showTab(S.tab);
  loadChallans().always(function () {
    if (opening.length) openEditor(opening, false);
    if (S.house) openHouse(S.house, S.form, false);
    if (S.loaded.households) renderHouseholds();       // the ✔ / ✖ marks need the challans
  });
  getJSON(urls.notes, { status: "open" }).done(function (data) { $("#sd-count-notes").text(data.notes.length || ""); });
})(jQuery);
