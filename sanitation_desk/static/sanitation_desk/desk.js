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

  /* ---- change detail: settle a record whose outcome is unknown ---------------------------- */
  $(document).on("click", ".sd-recheck", function () {
    var $button = $(this).prop("disabled", true).text("Asking AVNI…");
    postJSON($button.data("url")).done(function (data) {
      window.location.reload();
    }).fail(function (xhr) { $button.prop("disabled", false).text(message(xhr)); });
  });

  var $page = $("#sd-slum");
  if (!$page.length) return;
  try { window.localStorage.setItem("sd-last-slum", JSON.stringify(config.slum)); } catch (e) { /* private mode */ }

  /* ---- slum page state --------------------------------------------------------------------- */
  var S = { rows: [], byUuid: {}, ticked: {}, cards: [], tab: "challans", loaded: {}, filters: { q: "", phase: "", flag: "", from: "", to: "" } };
  var FILTER_IDS = { q: "#sd-q", phase: "#sd-phase", flag: "#sd-flag", from: "#sd-from", to: "#sd-to" };
  var SAVED = { verified: 1, unchanged: 1, dry_run: 1 };

  function readUrl() {
    var asked = new URLSearchParams(window.location.search);
    S.tab = asked.get("tab") || "challans";
    Object.keys(S.filters).forEach(function (key) { S.filters[key] = asked.get(key) || ""; });
    return (asked.get("open") || "").split(",").filter(Boolean);
  }
  function writeUrl(open, push) {
    var asked = new URLSearchParams();
    if (S.tab !== "challans") asked.set("tab", S.tab);
    Object.keys(S.filters).forEach(function (key) { if (S.filters[key]) asked.set(key, S.filters[key]); });
    if (open && open.length) asked.set("open", open.join(","));
    var text = asked.toString();
    window.history[push ? "pushState" : "replaceState"]({}, "", window.location.pathname + (text ? "?" + text : ""));
  }
  function openUuids() { return S.cards.map(function (card) { return card.uuid; }); }

  /* ---- tabs ------------------------------------------------------------------------------------ */
  function showTab(tab) {
    S.tab = $(".sd-tab[data-tab='" + tab + "']").length ? tab : "challans";
    $(".sd-tab").each(function () { $(this).toggleClass("is-on", $(this).data("tab") === S.tab).attr("aria-selected", $(this).data("tab") === S.tab); });
    $(".sd-pane").each(function () { this.hidden = $(this).data("pane") !== S.tab; });
    if (S.tab === "changes" && !S.loaded.changes) loadChanges();
    if (S.tab === "notes" && !S.loaded.notes) loadNotes();
  }
  $(".sd-tab").on("click", function () { showTab($(this).data("tab")); writeUrl(openUuids(), false); });

  /* ---- challan list ---------------------------------------------------------------------------- */
  function loadChallans() {
    $("#sd-challan-rows").html('<tr><td colspan="8" class="sd-muted">Asking AVNI…</td></tr>');
    return getJSON(urls.challans).done(function (data) {
      S.rows = data.rows;
      S.byUuid = {};
      data.rows.forEach(function (row) { S.byUuid[row.uuid] = row; });
      S.missing = data.missing || [];
      $("#sd-count-challans").text(data.rows.length);
      $("#sd-fresh").text("Challans: live from AVNI at " + data.read_at + (data.copy_synced ? " · Households: copy synced " + data.copy_synced : ""));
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
    var f = S.filters, q = f.q.trim().toLowerCase();
    return S.rows.filter(function (row) {
      if (f.phase && row.phase !== f.phase) return false;
      if (f.flag === "flagged" && !row.flags.length) return false;
      if (f.flag === "clean" && row.flags.length) return false;
      if (f.from && (!row.day || row.day < f.from)) return false;
      if (f.to && (!row.day || row.day > f.to)) return false;
      if (!q) return true;
      if (row.number.toLowerCase().indexOf(q) >= 0) return true;
      return row.households.some(function (h) { return String(h.number).toLowerCase().indexOf(q) >= 0; });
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
        "<td>" + row.flags.map(function (flag) { return '<span class="sd-flag">' + esc(flag) + "</span>"; }).join("") + "</td>" +
        "<td class=\"sd-nowrap\">" + esc(row.modified_shown) + '<div class="sd-muted">' + esc(row.modified_by) + "</div></td></tr>";
    }).join("");
    $("#sd-challan-rows").html(html || '<tr><td colspan="8" class="sd-muted">' +
      (S.rows.length ? "No challan matches these filters." : "No challan is registered in AVNI for this slum.") + "</td></tr>");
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
  $("#sd-refresh").on("click", function () { S.loaded = {}; loadChallans(); if (S.tab !== "challans") showTab(S.tab); });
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
    return { number: data.number, date: data.day || "", phase: data.phase, materials: data.materials.slice(), add: [], remove: {} };
  }
  function sameSet(a, b) { return a.length === b.length && a.slice().sort().join("|") === b.slice().sort().join("|"); }
  function wantedOf(card) {
    var d = card.data, w = card.w, wanted = {};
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
    $("#sd-editor-title").text(uuids.length === 1 ? "Challan" : plural(uuids.length, "challan", "challans") + " edited together");
    if (push) writeUrl(uuids, true);
    renderEditor();
    S.cards.forEach(function (card) { loadCard(card, prefill && prefill[card.uuid]); });
  }
  function closeEditor(fromHistory) {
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
    if (!card.data) return '<div class="sd-card sd-muted">Asking AVNI for this challan…</div>';
    var d = card.data, w = card.w, added = {};
    w.add.forEach(function (h) { added[h.uuid] = 1; });
    var was = function (changed, old) { return changed ? '<span class="sd-was">was ' + esc(old || "empty") + "</span>" : ""; };
    var materials = config.materials[w.phase];
    var chips = d.households.map(function (h) {
      var gone = w.remove[h.uuid];
      return '<span class="sd-chip' + (gone ? " is-gone" : "") + (h.known ? "" : " is-unknown") + '">' + esc(h.number) +
        '<button type="button" class="sd-chip-toggle" data-uuid="' + esc(h.uuid) + '">' + (gone ? "keep" : "remove") + "</button></span>";
    }).concat(w.add.map(function (h) {
      return '<span class="sd-chip is-new">+ ' + esc(h.number) + '<button type="button" class="sd-chip-drop" data-uuid="' + esc(h.uuid) + '">undo</button></span>';
    })).join("");
    var candidates = card.candidates || { fits: [], attention: [], ready: false };
    var notes = (card.notes || []).map(function (n) { return "<li><strong>" + esc(n.household_number) + "</strong>: " + esc(n.text) + ' <span class="sd-muted">' + esc(n.author) + ", " + esc(n.when) + "</span></li>"; }).join("");
    var history = (card.history || []).map(function (h) { return '<li><a href="' + esc(h.url) + '">' + esc(h.when) + "</a> " + esc(h.who) + ": " + esc(h.reason) + ' <span class="sd-muted">' + esc(h.result) + "</span></li>"; }).join("");
    return '<div class="sd-card" data-card="' + index + '">' +
      '<div class="sd-card-head"><h3>Challan ' + esc(d.number || "(no number)") + '</h3><span class="sd-muted">' + esc(d.phase) + " · delivered " + esc(d.day_shown) +
      " · last changed in AVNI " + esc(d.modified_shown) + " " + esc(d.modified_by) + " · " + plural(d.photos, "photo", "photos") + " (view only)</span></div>" +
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
      '<div class="sd-section">Add households</div>' +
      '<div class="sd-paste"><input class="ph-input sd-grow" data-field="paste" placeholder="Type or paste house numbers: 0583, 0584, 12A"><button type="button" class="ph-btn sd-paste-go">Add these</button></div>' +
      (card.pasteNote ? '<div class="ac-result ac-result--warn">' + esc(card.pasteNote) + "</div>" : "") +
      (candidates.ready === false ? '<p class="ac-note">Choose the phase, the materials and the date to see which households fit.</p>' :
        '<div class="sd-two">' + pickList("Fits this challan", candidates.fits, added, "fits") + pickList("Needs attention", candidates.attention, added, "attention") + "</div>" +
        '<p class="ac-note">From the web app\'s copy of AVNI' + (card.copySynced ? ", synced " + esc(card.copySynced) : "") + ". The households you add are read from AVNI again before the review.</p>") +
      (notes ? '<div class="sd-section">Open notes for these households</div><ul class="sd-warnings">' + notes + "</ul>" : "") +
      (history ? '<div class="sd-section">Earlier desk changes to this challan</div><ul class="sd-warnings">' + history + "</ul>" : "") +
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
      parts.push("<strong>" + esc(card.data.number || "challan") + ":</strong> " + bits.join(", "));
    });
    $("#sd-editor-summary").html(parts.length ? parts.join(" &nbsp;·&nbsp; ") : "No changes yet.");
    $("#sd-review").prop("disabled", !parts.length || !config.can_save).text(config.can_save ? "Review changes" : "You can read, not save");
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
    .on("keydown", "[data-field='paste']", function (event) { if (event.key === "Enter") { event.preventDefault(); $(this).siblings(".sd-paste-go").trigger("click"); } })
    .on("click", ".sd-paste-go", function () {
      var card = cardOf(this), text = $(this).siblings("[data-field='paste']").val();
      if (!String(text).trim()) return;
      postJSON(urls.resolve, { text: text }).done(function (data) {
        data.found.forEach(function (h) { addHousehold(card, h); });
        var notes = [];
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
    else if (!$("#sd-editor").prop("hidden")) closeEditor(false);
  });
  window.addEventListener("beforeunload", function (event) {
    if (dirtyCards().length) { event.preventDefault(); event.returnValue = ""; }
  });
  window.addEventListener("popstate", function () {
    var open = readUrl();
    showTab(S.tab);
    if (open.length) { if (open.join() !== openUuids().join()) openEditor(open, false); }
    else closeEditor(true);
  });

  /* ---- review and save ------------------------------------------------------------------------- */
  function valueText(value) {
    if (value === null || value === undefined || value === "") return "";
    if (Array.isArray(value)) return value.map(valueText).join(", ");
    if (typeof value === "object" && value.number !== undefined) return String(value.number);
    return String(value);
  }
  function fieldHtml(field) {
    var label = field.concept + (field.automatic ? " (updated automatically)" : "");
    var body = field.action === "add" ? '<span class="sd-new">+ ' + esc(valueText(field.new)) + "</span>" :
      field.action === "remove" ? '<span class="sd-old">' + esc(valueText(field.old)) + "</span> taken off" :
      field.action === "clear" ? '<span class="sd-old">' + esc(valueText(field.old)) + "</span> removed" :
      '<span class="sd-old">' + esc(valueText(field.old) || "empty") + '</span> → <span class="sd-new">' + esc(valueText(field.new)) + "</span>";
    return '<div class="sd-change sd-change--' + esc(field.action) + '"><span>' + esc(label) + "</span><span>" + body + "</span></div>";
  }

  $("#sd-review").on("click", function () {
    var items = dirtyCards().map(function (card) { return { uuid: card.uuid, seen: card.data.modified, wanted: wantedOf(card) }; });
    if (!items.length) return;
    var $button = $(this).prop("disabled", true).text("Reading from AVNI…");
    postJSON(urls.preview, { items: items }).done(renderReview).fail(function (xhr) {
      renderReview({ token: null, records: [], failure: message(xhr) });
    }).always(function () { renderSummary(); });
  });

  function renderReview(data) {
    S.preview = data;
    var changing = data.records.filter(function (r) { return !r.empty; });
    var hasErrors = data.records.some(function (r) { return r.errors.length; });
    $("#sd-review-title").text(data.failure ? "This could not be reviewed" : hasErrors ? "Fix these first" :
      !data.token ? "Nothing would change" : "Review: " + plural(changing.length, "record", "records") + " will change in AVNI");
    var html = data.failure ? '<div class="sd-error">' + esc(data.failure) + "</div>" : "";
    if (data.rule_notice) html += '<div class="sd-warning">' + esc(data.rule_notice) + "</div>";
    if (data.token && data.dry_run) html += '<div class="sd-warning"><span><strong>Dry run.</strong> Saving is switched off on this server: this will be checked and logged, and nothing will be sent to AVNI.</span></div>';
    data.records.forEach(function (record) {
      if (record.empty && !record.errors.length) return;
      html += '<div class="sd-review-record"><h3>' + esc(record.label) + "</h3>" +
        record.errors.map(function (error) { return '<div class="sd-error">' + esc(error) + "</div>"; }).join("") +
        record.fields.map(fieldHtml).join("") +
        record.warnings.map(function (warning) {
          return '<label class="sd-warning"><input type="checkbox" class="sd-ack" value="' + esc(warning.key) + '"><span>' + esc(warning.text) +
            (warning.blocks_phone ? "<small>The field team will not be able to save this challan in the app until this is corrected.</small>" : "") +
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
    updateSave();
  }
  function updateSave() {
    var ready = $(".sd-ack").length === $(".sd-ack:checked").length && $("#sd-category").val() &&
      String($("#sd-reason").val() || "").trim().length >= config.min_reason;
    $("#sd-save").prop("disabled", !ready);
  }
  $("#sd-review-panel").on("change input", ".sd-ack, #sd-category, #sd-reason", updateSave)
    .on("click", "#sd-review-back", function () { $("#sd-review-panel").prop("hidden", true); })
    .on("click", "#sd-save", function () {
      var $button = $(this).prop("disabled", true).text("Saving… do not close this page");
      S.saving = true;
      postJSON(urls.confirm, {
        token: S.preview.token, acknowledged: $(".sd-ack:checked").map(function () { return this.value; }).get(),
        category: $("#sd-category").val(), reason: $("#sd-reason").val(), note: $("#sd-note").val(),
      }).done(renderResult).fail(function (xhr) {
        var known = xhr.status === 400 || xhr.status === 403 || xhr.status === 429;
        $("#sd-save-error").text(known ? message(xhr) : "The save did not answer (" + (xhr.status || "no connection") +
          "). It may or may not have gone through. Open the change log to see what was written before you try again.").prop("hidden", false);
        if (xhr.status === 400) updateSave(); else $button.text(known ? "Not saved. Review the changes again." : "Outcome unknown. Check the change log.");
      }).always(function () { S.saving = false; });
    })
    .on("click", "#sd-result-done", function () { closeEditor(false); S.ticked = {}; S.loaded = {}; loadChallans(); })
    .on("click", "#sd-result-edit", function () { var open = openUuids(); $("#sd-review-panel").prop("hidden", true); openEditor(open, false); });

  function renderResult(data) {
    var bad = 0;
    var rows = data.records.map(function (record) {
      var card = S.cards.filter(function (c) { return c.uuid === record.record_uuid; })[0];
      if (!SAVED[record.status]) bad += 1;
      // a dry run sent nothing, so the typed edit is kept for the real save
      else if (card && record.status !== "dry_run") { dropDraft(card.uuid); card.saved = true; }
      return '<div class="sd-review-record"><h3>' + esc(record.label) + ' <span class="sd-status sd-status--' + esc(record.status) + '">' + esc(record.status_label) + "</span></h3>" +
        (record.error ? '<div class="sd-error">' + esc(record.error) + "</div>" : "") + "</div>";
    }).join("");
    $("#sd-review-title").text(data.dry_run ? "Dry run finished: nothing was sent to AVNI" : bad ? "Finished, with problems" : "Saved and checked");
    $("#sd-review-body").html(rows + '<p class="ac-note">' + esc(data.summary) + "</p>");
    $("#sd-review-foot").html('<a class="ph-btn" href="' + esc(data.url) + '">See this change in the log</a><span class="sd-grow"></span>' +
      (bad ? '<button type="button" class="ph-btn" id="sd-result-edit">Open the challans again</button>' : "") +
      '<button type="button" class="ph-btn ph-btn--primary" id="sd-result-done">Back to the slum</button>');
  }

  /* ---- changes tab ----------------------------------------------------------------------------- */
  function loadChanges() {
    S.loaded.changes = true;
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

  /* ---- start ----------------------------------------------------------------------------------- */
  var opening = readUrl();
  Object.keys(FILTER_IDS).forEach(function (key) { $(FILTER_IDS[key]).val(S.filters[key]); });
  showTab(S.tab);
  loadChallans().always(function () { if (opening.length) openEditor(opening, false); });
  getJSON(urls.notes, { status: "open" }).done(function (data) { $("#sd-count-notes").text(data.notes.length || ""); });
})(jQuery);
