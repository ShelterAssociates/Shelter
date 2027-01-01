/* The new mastersheet (/mastersheet/sheet/): one slum, its toilet journey, server-paged grids, drawer and actions.
 * Rows, search, sorting and filters all run on the server; the page asks for one page at a time.
 * Every stored value reaches the page through esc() or .text(); no inline handlers (CSP). */
(function ($) {
  "use strict";

  const config = JSON.parse(document.getElementById("ms-config").textContent);
  const allowed = config.allowed;
  const urls = config.urls;
  const PHASES = [["p1", "Phase 1"], ["p2", "Phase 2"], ["st", "Septic tank"], ["p3", "Phase 3 (door)"]];
  /* Bigger pages than before: the old page showed the whole slum at once, so "All" is offered too. */
  const LENGTHS = [[25, 100, 500, 1000, -1], [25, 100, 500, 1000, "All"]];
  const SIDE_LENGTHS = [25, 100, 500, 1000];   // no "All": a slum can have more members than one page holds
  const DEFAULT_LENGTH = 100;
  const STORE = "ms2-";
  const CELL_FLAGS = {
    agreement_date_str: ["a_missing", "a_amb"],
    phase_one_material_date_str: ["p1_missing", "p1_amb"],
    phase_two_material_date_str: ["p2_missing", "p2_amb"],
    phase_three_material_date_str: ["p3_missing", "p3_amb"],
    completion_date_str: [null, "c_amb"],
  };

  const LATE = { "#f9a4a4": "late_p1", "#f2f29f": "late_p2", "#aaf9a4": "late_p3", "#aaa4f4": "late_completion" };
  const LEGEND = [
    ["late_p1", "Phase 1 delayed"], ["late_p2", "Phase 2 delayed"], ["late_p3", "Phase 3 delayed"],
    ["late_completion", "Completion delayed"], ["missing_date", "Missing dates"], ["date_order", "Dates in the wrong order"],
    ["no_registration", "RHS not done"], ["material_shifted", "Material shifted"],
    ["incorrect_cpod", "Incorrect place of defecation"], ["written_off", "Written off"],
    ["completed_not_given", "Completed, material not given"],
  ];
  const SWATCH = { date_order: "order", missing_date: "missing", written_off: "off" };
  const SHIFTED_COLUMNS = ["p1_material_shifted_to", "p2_material_shifted_to", "p3_material_shifted_to", "st_material_shifted_to"];
  const MONITORED = [["p1", "Phase 1"], ["p2", "Phase 2"], ["p3", "Phase 3 (door)"]];
  const GRID_TABS = config.tabs.map(function (t) { return t.key; });

  const state = {
    slum: null, meta: null, tab: null, view: null, scope: { from: "", to: "", houses: "" },
    grid: null, columns: [], sub: "accounts", side: null, selected: {}, house: null, houses: [], legend: [],
    loading: null, pending: null, forms: [], formGroups: [], shown: [],
    monitor: [], given: { from: null, to: "" }, counts: null,
  };
  function pageLength() {
    const saved = Number(window.localStorage.getItem(STORE + "page-length"));
    return saved > 0 && LENGTHS[0].indexOf(saved) !== -1 ? saved : DEFAULT_LENGTH;   // an old "All" is not reused
  }

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function val(row, key) {
    return row ? row[key] : null;
  }
  function has(row, key) {
    const v = val(row, key);
    return v !== null && v !== undefined && String(v).trim() !== "";
  }
  function fmt(n) {
    return Number(n || 0).toLocaleString("en-IN");
  }
  function slug(text) {
    return String(text || "").toLowerCase().replace(/[^a-z]+/g, "-").replace(/^-|-$/g, "");
  }
  function day(iso) {
    if (!iso) return "";
    const d = new Date(iso + "T00:00:00");
    return isNaN(d) ? iso : d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  }
  function postJSON(url, body) {
    return $.ajax({ type: "POST", url: url, data: JSON.stringify(body), contentType: "application/json", dataType: "json" });
  }
  /* DataTables' request reduced to what the server reads: page, search, sort key, filled column filters. */
  function compact(d, keyAt) {
    const filters = {};
    (d.columns || []).forEach(function (c, i) {
      if (c.search && c.search.value && keyAt(i)) filters[keyAt(i)] = c.search.value;
    });
    const order = (d.order || [])[0];
    return {
      draw: d.draw, start: d.start, length: d.length, search: d.search ? d.search.value : "",
      order: order ? keyAt(order.column) || "" : "", dir: order ? order.dir : "asc", filters: filters,
    };
  }
  function scopeParams() {
    return { slum: state.slum.id, from: state.scope.from, to: state.scope.to, houses: state.scope.houses };
  }
  function remember() {
    const p = new URLSearchParams();
    if (state.slum) p.set("slum", state.slum.id);
    if (state.tab) p.set("tab", state.tab);
    if (state.view) p.set("view", state.view.key);
    ["from", "to", "houses"].forEach(function (k) { if (state.scope[k]) p.set(k, state.scope[k]); });
    if (state.forms.length) p.set("forms", state.forms.join(","));
    if (state.monitor.length) p.set("monitor", state.monitor.join(","));
    if (state.given.from !== null) p.set("given_from", state.given.from);   // empty on purpose stays empty
    if (state.given.to) p.set("given_to", state.given.to);
    window.history.replaceState(null, "", "?" + p.toString());
  }

  /* ---- journey, facts and the chosen view ---------------------------------------------------- */

  function viewLabel(key) {
    const parts = key.split(":");
    const summary = state.meta.summary;
    const stage = summary.stages.filter(function (s) { return s.key === parts[1]; })[0];
    if (parts[0] === "reached" && stage) return "Reached " + stage.name;
    if (parts[0] === "waiting" && stage) return "Waiting for " + stage.name;
    if (parts[0] === "fact") {
      const fact = summary.facts.filter(function (f) { return f.key === parts[1]; })[0];
      return fact ? "Households " + fact.label : key;
    }
    if (parts[0] === "check") {
      const check = summary.checks.filter(function (c) { return c.key === parts[1]; })[0];
      return check ? check.title : key;
    }
    return key;
  }

  function drawJourney() {
    const summary = state.meta.summary;
    const top = Math.max.apply(null, summary.stages.map(function (s) { return s.count; }).concat([1]));
    const on = state.view && state.view.key;
    const $ladder = $("#ms-ladder").empty();
    summary.stages.forEach(function (s) {
      const $bar = $("<button type='button' class='ms-step'>").attr("data-view", "reached:" + s.key)
        .toggleClass("is-on", on === "reached:" + s.key)
        .append($("<span class='ms-step-bar'>").append(
          $("<span class='ms-step-fill'>").css("height", Math.round(100 * s.count / top) + "%")))
        .append($("<span class='ms-step-num'>").text(fmt(s.count)))
        .append($("<span class='ms-step-name'>").text(s.name));
      const $gap = $("<button type='button' class='ms-gap'>").toggleClass("is-on", on === "waiting:" + s.key);
      if (s.waiting) $gap.attr("data-view", "waiting:" + s.key).text(fmt(s.waiting) + " still waiting");
      $ladder.append($("<div>").append($bar, $gap));
    });
    const $facts = $("#ms-facts").empty();
    summary.facts.forEach(function (f) {
      $facts.append($("<button type='button' class='ms-fact'>").attr("data-view", "fact:" + f.key)
        .toggleClass("is-due", !!(f.due && f.count)).toggleClass("is-on", on === "fact:" + f.key)
        .append($("<b>").text(fmt(f.count)), document.createTextNode(f.label)));
    });
    if (summary.phases_delivered) {
      $facts.append($("<span class='ms-fact'>").append($("<b>").text((summary.monitored_share || 0) + "%"),
        document.createTextNode("of delivered phases monitored (" + fmt(summary.phases_monitored) + " of " +
          fmt(summary.phases_delivered) + ")")));
    }
    const count = function (key) { return (summary.stages.filter(function (s) { return s.key === key; })[0] || {}).count || 0; };
    const due = (summary.facts.filter(function (f) { return f.key === "due"; })[0] || {}).count || 0;
    $("#ms-journey-brief").text(fmt(count("agreement")) + " agreements · " + fmt(count("completed")) + " completed · " +
      fmt(count("monitored")) + " monitored · " + fmt(due) + " with monitoring due");
    const scoped = state.scope.from || state.scope.to || state.scope.houses;
    const compulsory = "Monitoring is compulsory for material delivered from " + day(state.meta.monitoring_from) + ".";
    $("#ms-journey-note").text(scoped
      ? fmt(state.meta.scoped) + " of " + fmt(state.meta.total) + " households are inside the chosen dates and numbers. " + compulsory
      : "Click a stage to list its households, or the number under it to list those still waiting. " + compulsory);
    $("#ms-reset").prop("hidden", !scoped);
    const since = state.meta.monitoring_from;
    $("#ms-since-monitoring").prop("hidden", !since || state.scope.from === since)
      .text(since ? "Only agreements from " + day(since) : "");
  }

  function drawFilterChip() {
    const $f = $("#ms-filters").empty();
    if (state.view) {
      $f.append($("<span class='ms-filter'>").append($("<span>").text(state.view.label),
        $("<button type='button' aria-label='Clear filter' id='ms-clear'>").text("×")));
    }
  }

  function setView(key) {
    state.view = key ? { key: key, label: viewLabel(key) } : null;
    drawJourney();
    drawFilterChip();
    if (state.grid) state.grid.ajax.reload();
    remember();
  }
  $(document).on("click", "[data-view]", function () {
    const key = $(this).attr("data-view");
    if (state.view && state.view.key === key) return setView(null);
    let target = state.tab;
    const section = key.indexOf("check:") === 0 ? checkSection(key.slice(6)) : "";
    if (key === "fact:due" || key === "check:monitoring_due" || key.indexOf(":monitored") !== -1) target = "monitoring";
    else if (key === "fact:mhm" || key === "fact:cup_back" || section === "mhm") target = "mhm";
    else if (key === "fact:mobilised" || section === "mobilisation") target = "mobilisation";
    else if (section === "rhs") target = "rhs";
    else if (/^(reached|waiting|check):/.test(key) && state.tab !== "everything") target = "toilet";
    else if (["checks", "accounts", "members"].indexOf(state.tab) !== -1) target = "overview";
    if (target !== state.tab) showTab(target);
    setView(key);
  });
  $(document).on("click", "#ms-clear", function () { setView(null); });

  /* ---- scope: agreement dates and household numbers -------------------------------------------- */

  function applyScope(scope) {
    state.scope = scope;
    $("#ms-from").val(scope.from);
    $("#ms-to").val(scope.to);
    $("#ms-houses").val(scope.houses);
    loadSummary(false).done(function () {
      if (state.grid) state.grid.ajax.reload();
      state.side = null;
      if (state.tab === "accounts" || state.tab === "members") loadSide(state.tab);
    });
    remember();
  }
  $("#ms-apply").on("click", function () {
    applyScope({ from: $("#ms-from").val(), to: $("#ms-to").val(), houses: $("#ms-houses").val().trim() });
  });
  $("#ms-houses").on("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); $("#ms-apply").trigger("click"); }
  });
  $("#ms-reset").on("click", function () { applyScope({ from: "", to: "", houses: "" }); });
  $("#ms-since-monitoring").on("click", function () {
    applyScope({ from: state.meta.monitoring_from, to: state.scope.to, houses: state.scope.houses });
  });
  /* The journey folds to one line under its arrow; the choice is kept for the next visit. */
  function journeyHidden(hidden) {
    $("#ms-journey").toggleClass("is-folded", hidden);
    $("#ms-journey-body, #ms-journey-note").prop("hidden", hidden);
    $("#ms-journey-brief").prop("hidden", !hidden);
    $("#ms-journey-word").text(hidden ? "Show" : "Hide");
    $("#ms-journey-toggle").attr("aria-expanded", String(!hidden));
    window.localStorage.setItem("ms-journey-hidden", hidden ? "1" : "");
  }
  $("#ms-journey-toggle").on("click", function () { journeyHidden(!$("#ms-journey").hasClass("is-folded")); });

  /* ---- tabs ---------------------------------------------------------------------------------- */

  function tabs() {
    const list = config.tabs.filter(function (t) { return t.key !== "everything"; });
    if (allowed.accounts) list.push({ key: "accounts", title: "Accounts and challans" });
    if (allowed.members) list.push({ key: "members", title: "Members" });
    list.push({ key: "checks", title: "Data checks" });
    list.push(config.tabs.filter(function (t) { return t.key === "everything"; })[0]);
    return list;
  }
  function checkSection(key) {
    const found = (config.check_sections || []).filter(function (sec) { return sec.checks.indexOf(key) !== -1; })[0];
    return found ? found.key : "";
  }
  function tab(key) {
    return tabs().filter(function (t) { return t.key === key; })[0] || tabs()[0];
  }
  function drawTabs() {
    const $tabs = $("#ms-tabs").empty();
    const flagged = state.meta.summary.facts.filter(function (f) { return f.key === "checks"; })[0];
    tabs().forEach(function (t) {
      const $t = $("<button type='button' class='ms-tab'>").attr("data-tab", t.key).text(t.title)
        .toggleClass("is-on", t.key === state.tab);
      if (t.key === "checks" && flagged && flagged.count) $t.append($("<span class='ms-count'>").text(fmt(flagged.count)));
      $tabs.append($t);
    });
  }
  /* A skeleton over the grid while a tab switches or a page loads; shown only when it takes a moment. */
  let coverTimer = null;
  function cover(on) {
    clearTimeout(coverTimer);
    if (on) coverTimer = setTimeout(function () { $("#ms-grid-cover").prop("hidden", false); }, 120);
    else $("#ms-grid-cover").prop("hidden", true);
  }
  /* Changing the grid's columns (a tab, a section, a form) holds the browser for a moment: show the skeleton
     first, then do the work; the rows request that follows hides it. */
  function covered(work) {
    clearTimeout(coverTimer);
    $("#ms-grid-cover").prop("hidden", false);
    setTimeout(function () {
      work();
      if (!state.pending) cover(false);
    }, 30);
  }

  function showTab(key) {
    const t = tab(key);
    const before = state.tab;
    state.tab = t.key;
    const filtered = state.monitor.length && (before === "monitoring") !== (t.key === "monitoring");
    $("#ms-monitor").prop("hidden", t.key !== "monitoring");
    $("#ms-tabs .ms-tab").each(function () { $(this).toggleClass("is-on", $(this).attr("data-tab") === t.key); });
    $("#ms-grid-view").prop("hidden", ["checks", "accounts", "members"].indexOf(t.key) !== -1);
    $("#ms-checks-view").prop("hidden", t.key !== "checks");
    $("#ms-accounts-view").prop("hidden", t.key !== "accounts");
    $("#ms-members-view").prop("hidden", t.key !== "members");
    if (t.groups !== undefined) showGroups(groupsFor(t.key).concat(state.forms.map(function (k) { return "form:" + k; })), filtered);
    if (filtered && state.grid) state.grid.ajax.reload();
    if (!state.pending) cover(false);
    if (t.key === "checks") drawChecks();
    if (t.key === "accounts" || t.key === "members") loadSide(t.key);
    remember();
  }
  $(document).on("click", "#ms-tabs [data-tab]", function () {
    const key = $(this).attr("data-tab");
    if (key === state.tab) return;
    $("#ms-tabs .ms-tab").each(function () { $(this).toggleClass("is-on", $(this).attr("data-tab") === key); });
    if (GRID_TABS.indexOf(key) !== -1 && GRID_TABS.indexOf(state.tab) !== -1) {
      covered(function () { showTab(key); });
    } else {
      showTab(key);
    }
  });
  function groupsFor(key) {
    const saved = window.localStorage.getItem(STORE + "groups-" + key);
    if (saved) {
      try { return JSON.parse(saved).filter(function (k) { return k.indexOf("form:") !== 0; }); } catch (e) { /* stale */ }
    }
    const t = tab(key);
    if (t.groups) return t.groups.slice();
    return state.meta.groups.map(function (g) { return g.key; }).filter(function (k) {
      return (config.repeats || []).indexOf(k) === -1;
    });
  }
  function allGroups() {
    return state.meta.groups.concat(state.formGroups);
  }

  /* ---- household grid (server-side) ----------------------------------------------------------- */

  function render(col) {
    return function (data, type, row) {
      if (data === null || data === undefined || data === "") return "";
      const text = String(Array.isArray(data) ? data.join(", ") : data).trim();
      if (col.data === "Household_number") {
        return "<span class='ms-house" + (has(row, "no_rhs_flag") ? " ms-noreg" : "") + "'>" + esc(text) + "</span>";
      }
      if (text === "Written-off") return "<span class='ms-badge-off'>Written-off</span>";
      if (col.kind === "status") return "<span class='ms-st ms-st-" + slug(text) + "'>" + esc(text) + "</span>";
      if (col.kind === "checks") {
        return text.split(", ").map(function (t) { return "<span class='ms-check'>" + esc(t) + "</span>"; }).join("");
      }
      if (col.kind === "paid") return "<span class='" + (text === "Paid" ? "ms-yes" : "ms-no") + "'>" + esc(text) + "</span>";
      if (/_photo_url$/.test(col.data)) {
        return "<a class='ms-link' target='_blank' rel='noopener' href='" + esc(text) + "'>Open photo</a>";
      }
      if (text === "Yes" || text === "true") return "<span class='ms-yes'>Yes</span>";
      return esc(text);
    };
  }
  function cellClass(td, key, row) {
    const flags = CELL_FLAGS[key];
    if (flags) {
      if (flags[1] && has(row, flags[1])) td.className += " ms-hl-order";
      else if (flags[0] && has(row, flags[0])) td.className += " ms-hl-missing";
    }
    if (key === "status" && LATE[val(row, "delay_flag")]) td.className += " ms-hl-" + LATE[val(row, "delay_flag")];
    if (key === "Household_number" && has(row, "no_rhs_flag")) td.className += " ms-hl-no_registration";
    if (SHIFTED_COLUMNS.indexOf(key) !== -1 && has(row, key)) td.className += " ms-hl-material_shifted";
    if (key === "current place of defecation" && has(row, "incorrect_cpod")) td.className += " ms-hl-incorrect_cpod";
    if (key === "not_given" && has(row, key)) td.className += " ms-hl-completed_not_given";
  }

  function drawLegend() {
    const counts = {};
    state.meta.summary.checks.forEach(function (c) { counts[c.key] = c.count; });
    const $legend = $("#ms-legend").empty();
    LEGEND.forEach(function (item) {
      const swatch = "ms-hl-" + (SWATCH[item[0]] || item[0]);
      $legend.append($("<label>").append(
        $("<input type='checkbox'>").val(item[0]).prop("checked", state.legend.indexOf(item[0]) !== -1),
        $("<span class='ms-swatch'>").addClass(swatch),
        document.createTextNode(item[1]), $("<span class='ms-count'>").text("(" + fmt(counts[item[0]]) + ")")));
    });
  }
  $("#ms-legend").on("change", "input", function () {
    state.legend = $("#ms-legend input:checked").map(function () { return this.value; }).get();
    if (state.grid) state.grid.ajax.reload();
  });

  /* ---- monitoring filter (Monitoring tab): per phase, material given in the chosen days, visit done or not ---- */

  function monitorParams() {
    if (state.tab !== "monitoring") return { monitor: [], given_from: "", given_to: "" };
    return { monitor: state.monitor, given_from: state.given.from || "", given_to: state.given.to || "" };
  }
  function drawMonitor() {
    const counts = state.counts || {};
    const $phases = $("#ms-monitor-phases").empty();
    MONITORED.forEach(function (pair) {
      const found = counts[pair[0]] || {};
      const $group = $("<span class='ms-monitor-phase'>").append($("<b>").text(pair[1]));
      [["open", "monitoring not done"], ["done", "monitored"]].forEach(function (choice) {
        const value = pair[0] + ":" + choice[0];
        $group.append($("<label>").toggleClass("is-due", choice[0] === "open").append(
          $("<input type='checkbox'>").val(value).prop("checked", state.monitor.indexOf(value) !== -1),
          document.createTextNode(choice[1]), $("<span class='ms-count'>").text("(" + fmt(found[choice[0]] || 0) + ")")));
      });
      $phases.append($group);
    });
    $("#ms-given-from").val(state.given.from || "");
    $("#ms-given-to").val(state.given.to || "");
    $("#ms-monitor-clear").prop("hidden", !state.monitor.length);
  }
  function monitorChanged() {
    state.monitor = $("#ms-monitor-phases input:checked").map(function () { return this.value; }).get();
    $("#ms-monitor-clear").prop("hidden", !state.monitor.length);
    remember();
    if (state.grid) state.grid.ajax.reload();
  }
  $("#ms-monitor-phases").on("change", "input", monitorChanged);
  $("#ms-given-from, #ms-given-to").on("change", function () {
    state.given = { from: $("#ms-given-from").val(), to: $("#ms-given-to").val() };
    remember();
    if (state.grid) state.grid.ajax.reload();
  });
  $("#ms-monitor-clear").on("click", function () {
    $("#ms-monitor-phases input").prop("checked", false);
    monitorChanged();
  });

  function buildGrid() {
    if (state.grid) {
      state.grid.destroy();
      $("#ms-grid").empty();
    }
    const columns = [];
    const $groups = $("<tr class='ms-groups'>");
    const $titles = $("<tr>");
    const $foot = $("<tr>");
    $("#ms-grid-view").toggleClass("ms-nopick", !allowed.sponsor);
    if (allowed.sponsor) {
      columns.push({ data: null, orderable: false, searchable: false, className: "ms-pick ms-fix1", group: "house",
        render: function (d, type, row) {
          const house = val(row, "Household_number");
          return "<input type='checkbox' class='ms-pick-box' aria-label='Tick household " + esc(house) + "'" +
            (state.selected[house] !== undefined ? " checked" : "") + " value='" + esc(house) + "'>";
        } });
      $groups.append($("<th class='ms-fix1'>"));
      $titles.append($("<th>").text("Tick"));
      $foot.append($("<th class='ms-fix1'>"));
    }
    allGroups().forEach(function (g) {
      if (!g.columns.length) return;
      $groups.append($("<th>").attr("colspan", g.columns.length).toggleClass("ms-fix2", g.key === "house").text(g.title));
      g.columns.forEach(function (col) {
        const fixed = col.data === "Household_number";
        columns.push({
          data: function (row) { return row[col.data]; }, defaultContent: "", group: g.key, render: render(col), key: col.data,
          className: fixed ? "ms-fix2" : "",
          createdCell: function (td, cellData, rowData) { cellClass(td, col.data, rowData); },
        });
        $titles.append($("<th>").text(col.title));
        $foot.append($("<th>").toggleClass("ms-fix2", fixed)
          .append($("<input type='search'>").attr("aria-label", "Filter " + col.title)));
      });
    });
    $("#ms-grid").append($("<thead>").append($groups, $titles), $("<tfoot>").append($foot));
    state.columns = columns;
    const firstData = allowed.sponsor ? 1 : 0;
    state.grid = $("#ms-grid").DataTable({
      serverSide: true,
      processing: true,
      ajax: function (d, callback) {
        const previous = state.pending;
        state.pending = null;
        if (previous) previous.abort();
        state.query = compact(d, function (i) { return columns[i] && columns[i].key; });
        const body = $.extend({}, state.query, scopeParams(),
          { view: state.view ? state.view.key : "", legend: state.legend, keys: visibleKeys(), forms: state.forms }, monitorParams());
        cover(true);
        const asking = postJSON(urls.rows, body);
        state.pending = asking;
        asking.done(function (json) {
          if (json.houses) state.houses = json.houses;
          if (json.monitor) { state.counts = json.monitor; drawMonitor(); }
          callback(json);
        }).fail(function (xhr, status) {
          if (status !== "abort") callback({ draw: d.draw, recordsTotal: 0, recordsFiltered: 0, data: [] });
        }).always(function () {
          if (state.pending === asking) { state.pending = null; cover(false); }
        });
      },
      columns: columns,
      autoWidth: false,
      scrollX: true,
      pageLength: pageLength(),
      lengthMenu: LENGTHS,
      searchDelay: 400,
      deferLoading: 0,
      order: [[firstData, "asc"]],
      dom: "rt<'ms-bar'ilp>",
      language: {
        info: "_START_ to _END_ of _TOTAL_ households", infoFiltered: "(of _MAX_)", infoEmpty: "No households",
        lengthMenu: "Show _MENU_ at a time", processing: "",
        emptyTable: "No household matches.", zeroRecords: "No household matches.",
      },
      rowCallback: function (tr, row) {
        $(tr).toggleClass("ms-row-off", val(row, "status") === "Written-off")
          .toggleClass("is-open", val(row, "Household_number") === state.house);
      },
    });
    state.grid.on("draw", function () {
      $("#ms-shown").text(fmt(state.grid.page.info().recordsDisplay) + " households");
    });
    state.grid.on("length", function (e, settings, length) {
      if (length > 0) window.localStorage.setItem(STORE + "page-length", String(length));   // "All" is for this visit only
    });
    $("#ms-find").val("");
  }

  function showGroups(keys, quiet) {
    if (!state.grid) return;
    const on = new Set(keys.concat(["house"]));
    state.shown = Array.from(on);
    const show = [];
    const hide = [];
    state.columns.forEach(function (col, i) { (on.has(col.group) ? show : hide).push(i); });
    state.grid.columns(hide).visible(false, false);
    state.grid.columns(show).visible(true, false);
    if (quiet) state.grid.columns.adjust();
    else state.grid.columns.adjust().draw(false);
    drawChips();
  }
  /* Section chips: every section is one click away, as the old page's section buttons were. */
  function drawChips() {
    const on = new Set(state.shown);
    const $chips = $("#ms-chips").empty();
    allGroups().forEach(function (g) {
      if (g.key === "house" || !g.columns.length) return;
      const $chip = $("<button type='button' class='ms-chip'>").attr("data-group", g.key)
        .attr("aria-pressed", String(on.has(g.key))).toggleClass("is-on", on.has(g.key)).toggleClass("is-form", !!g.form)
        .append($("<span>").text(g.title));
      if (g.form) {
        $chip.append($("<span class='ms-chip-x' role='button' aria-label='Remove this form'>").attr("data-drop", g.key).text("×"));
      }
      $chips.append($chip);
    });
    const $pick = $("#ms-form-pick").empty().append($("<option value=''>").text(
      state.forms.length >= (config.max_forms || 6) ? "Remove a form to add another" : "+ Add an AVNI form"));
    (state.meta.forms || []).forEach(function (f) {
      if (state.forms.indexOf(f.key) !== -1) return;
      $pick.append($("<option>").val(f.key).text(f.name + " (" + fmt(f.houses) + " houses)"));
    });
    $pick.prop("disabled", state.forms.length >= (config.max_forms || 6) || !(state.meta.forms || []).length);
  }
  $("#ms-chips").on("click", "[data-drop]", function (e) {
    e.stopPropagation();
    dropForm($(this).attr("data-drop").slice(5));
  });
  $("#ms-chips").on("click", "[data-group]", function () {
    const key = $(this).attr("data-group");
    const on = state.shown.filter(function (k) { return k !== "house"; });
    const keys = on.indexOf(key) === -1 ? on.concat([key]) : on.filter(function (k) { return k !== key; });
    window.localStorage.setItem(STORE + "groups-" + state.tab, JSON.stringify(keys.filter(function (k) {
      return k.indexOf("form:") !== 0;
    })));
    $(this).toggleClass("is-on").attr("aria-pressed", String(on.indexOf(key) === -1));
    covered(function () { showGroups(keys); });
  });
  $("#ms-form-pick").on("change", function () {
    const key = this.value;
    if (key) addForm(key);
  });
  function addForm(key, quiet) {
    if (state.forms.indexOf(key) !== -1) return $.Deferred().resolve().promise();
    $("#ms-form-pick").prop("disabled", true);
    if (!quiet) { clearTimeout(coverTimer); $("#ms-grid-cover").prop("hidden", false); }
    const slum = state.slum.id;
    return $.getJSON(urls.form, { slum: slum, key: key }).done(function (json) {
      if (!state.slum || state.slum.id !== slum || state.forms.indexOf(key) !== -1) return;
      state.forms.push(key);
      state.formGroups.push(json.group);
      if (!quiet) covered(rebuild);
    }).fail(function () {
      cover(false);
      window.alert("This form could not be added. Reload the page and try again.");
    }).always(function () { drawChips(); });
  }
  function dropForm(key) {
    state.forms = state.forms.filter(function (k) { return k !== key; });
    state.formGroups = state.formGroups.filter(function (g) { return g.key !== "form:" + key; });
    covered(rebuild);
  }
  /* The grid's columns change when a form is added or dropped: build it again and keep the tab's sections. */
  function rebuild() {
    const keep = state.shown.filter(function (k) { return k !== "house" && k.indexOf("form:") !== 0; });
    buildGrid();
    showGroups(keep.concat(state.forms.map(function (k) { return "form:" + k; })));
    remember();
  }
  let findTimer = null;
  $("#ms-find").on("input", function () {
    const value = this.value;
    clearTimeout(findTimer);
    findTimer = setTimeout(function () { if (state.grid) state.grid.search(value).draw(); }, 400);
  });
  let footTimer = null;
  $("#ms-grid-view").on("input", "tfoot input", function () {
    const input = this;
    clearTimeout(footTimer);
    footTimer = setTimeout(function () {
      const visible = state.grid.columns(":visible").indexes().toArray();
      const column = visible[$(input).closest("th").index()];
      if (column !== undefined) state.grid.column(column).search(input.value).draw();
    }, 400);
  });
  $(document).on("click", ".ms-pick", function (e) { e.stopPropagation(); });
  $(document).on("change", ".ms-pick-box", function () {
    const row = state.grid.row($(this).closest("tr")).data();
    if (this.checked) state.selected[this.value] = val(row, "assign_status");
    else delete state.selected[this.value];
  });
  $(document).on("click", "#ms-grid-view tbody a", function (e) { e.stopPropagation(); });
  $(document).on("click", "#ms-grid-view tbody tr", function () {
    const row = state.grid.row(this).data();
    if (!row) return;
    openHouse(val(row, "Household_number"));
    $(this).addClass("is-open");
  });

  /* ---- data checks --------------------------------------------------------------------------- */

  function drawChecks() {
    const $list = $("#ms-checks").empty();
    const byKey = {};
    state.meta.summary.checks.forEach(function (c) { byKey[c.key] = c; });
    (config.check_sections || []).forEach(function (sec) {
      const cards = sec.checks.map(function (k) { return byKey[k]; }).filter(Boolean);
      if (!cards.length) return;
      const total = cards.reduce(function (n, c) { return n + c.count; }, 0);
      const $cards = $("<div class='ms-check-cards'>");
      cards.forEach(function (c) {
        const $wrap = $("<div class='ms-checkwrap'>").append(
          $("<button type='button' class='ms-checkcard'>").attr("data-view", "check:" + c.key).toggleClass("is-zero", !c.count)
            .append($("<b>").text(fmt(c.count)), $("<div>").append($("<strong>").text(c.title), $("<span>").text(c.help))));
        $cards.append($wrap);
      });
      $list.append($("<section class='ms-check-section'>").append(
        $("<h3>").text(sec.title).append($("<span>").text(fmt(total) + " to look at")), $cards));
    });
  }

  /* ---- drawer ------------------------------------------------------------------------------- */

  function kv(pairs) {
    const $dl = $("<dl class='ms-kv'>");
    pairs.forEach(function (p) {
      if (p[1] === null || p[1] === undefined || String(p[1]).trim() === "") return;
      $dl.append($("<dt>").text(p[0]), $("<dd>").text(String(p[1]).trim()));
    });
    return $dl;
  }
  function photoLinks(list) {
    const $wrap = $("<div class='ms-links'>");
    list.forEach(function (raw, i) {
      $wrap.append($("<a class='ms-link' target='_blank' rel='noopener'>")
        .attr("href", urls.photo + "?u=" + encodeURIComponent(raw)).text("Photo " + (i + 1)));
    });
    return $wrap;
  }
  function miniTable(head, rows) {
    const $t = $("<table class='ms-mini'>").append($("<tr>").append(head.map(function (h) { return $("<th>").text(h); })));
    rows.forEach(function (r) {
      $t.append($("<tr>").append(r.map(function (c) { return $("<td>").text(c === null || c === undefined ? "" : c); })));
    });
    return $t;
  }

  function openHouse(house) {
    state.house = house;
    $("#ms-grid-view tbody tr").removeClass("is-open");
    $("#ms-drawer-title").text("House " + house);
    $("#ms-drawer-sub").text("");
    $("#ms-drawer-body").empty().append($("<div class='ms-loading'>").text("Loading the household…"));
    $("#ms-drawer").addClass("is-open").attr("aria-hidden", "false");
    $("#ms-scrim").addClass("is-open");
    $.getJSON(urls.household, { slum: state.slum.id, house: house }).done(drawHouse).fail(function () {
      $("#ms-drawer-body").empty().append($("<p>").text("This household could not be loaded. Reload the page and try again."));
    });
  }

  function drawHouse(h) {
    const row = h.row;
    const head = row["group_og5bx85/Full_name_of_the_head_of_the_household"];
    $("#ms-drawer-title").text("House " + row.Household_number + (head ? ", " + head : ""));
    $("#ms-drawer-sub").text([row.Type_of_structure_occupancy || (row.no_rhs_flag ? "No registration" : ""),
      row.status, row.toilet_form && ("Toilet form: " + row.toilet_form)].filter(Boolean).join(" | "));
    const $b = $("#ms-drawer-body").empty();

    const $links = $("<div class='ms-links'>");
    h.admin.forEach(function (l) { $links.append($("<a class='ms-link' target='_blank' rel='noopener'>").attr("href", l[1]).text(l[0])); });
    if (row.rhs_uuid) {
      $links.append($("<a class='ms-link' target='_blank' rel='noopener'>")
        .attr("href", h.avni + "#/app/subject?uuid=" + encodeURIComponent(row.rhs_uuid)).text("Open in AVNI"));
    }
    if (row.verification) {
      $links.append($("<a class='ms-link' target='_blank' rel='noopener'>")
        .attr("href", "/verification/household/" + state.slum.id + "/" + encodeURIComponent(row.Household_number) + "/").text("Data verification"));
    }
    if (row.family_photo_url) $links.append($("<a class='ms-link' target='_blank' rel='noopener'>").attr("href", row.family_photo_url).text("Family photo"));
    if (row.toilet_photo_url) $links.append($("<a class='ms-link' target='_blank' rel='noopener'>").attr("href", row.toilet_photo_url).text("Toilet photo"));
    $b.append($links);

    $b.append($("<h4>").text("Toilet journey by phase"));
    const notGiven = String(row.not_given || "").split(", ");
    const $phases = $("<div class='ms-phases'>");
    PHASES.forEach(function (p) {
      const ph = h.phases[p[0]] || {};
      const $p = $("<div class='ms-phase'>").append($("<strong>").text(p[1]));
      $p.append($("<div>").text(ph.delivered ? "Delivered " + day(ph.delivered)
        : notGiven.indexOf(p[1]) !== -1 ? "Not given, toilet completed" : "Not delivered"));
      if (ph.vendors) $p.append($("<div>").text(ph.vendors));
      $p.append($("<div>").text(ph.challans ? ph.challans + " challan" + (ph.challans > 1 ? "s" : "")
        : ph.received ? "Came from another house" : "No challan"));
      if (ph.invoices && ph.invoices.length) {
        $p.append($("<div>").text("Invoice " + ph.invoices.join(", ") + (ph.paid === false ? " (unpaid)" : ph.paid ? " (paid)" : "")));
      }
      $p.append($("<div>").append($("<span>").addClass("ms-st ms-st-" + slug(ph.monitoring)).text(
        (ph.monitoring || "") + (ph.monitored_on ? " " + day(ph.monitored_on) : ""))));
      $phases.append($p);
    });
    $b.append($phases);
    const moved = [["Received from", row.received_from], ["Shifted to", row.shifted_to],
      ["Extra material", row.extra_material], ["Material total", row.material_total]].filter(function (p) { return p[1]; });
    if (moved.length) $b.append($("<h4>").text("Shifted and extra material"), kv(moved));
    const mhmPairs = [["Members in the MHM programme", row.mhm_enrolled], ["Cups given", row.mhm_cup_given],
      ["First cup given", day(row.mhm_first_cup)], ["Follow-ups made", row.mhm_followups],
      ["Last follow-up", day(row.mhm_last_followup)], ["Cup used (latest answer per member)", row.mhm_last_answers],
      ["Cup follow-up", row.mhm_cup_status], ["Impact assessment", row.mhm_impact]];
    if (mhmPairs.some(function (p) { return p[1]; })) $b.append($("<h4>").text("Menstrual hygiene (MHM)"), kv(mhmPairs));
    const mobPairs = [["Activities attended", row.activities], ["Last activity", day(row.mob_last)],
      ["Activities", row.mob_attended], ["Not yet attended", row.mob_missing]];
    if (row.activities) $b.append($("<h4>").text("Mobilisation"), kv(mobPairs));
    if ((row.checks || []).length) {
      const titles = {};
      state.meta.summary.checks.forEach(function (c) { titles[c.key] = c.title; });
      $b.append($("<h4>").text("Data checks"), $("<div>").append((row.checks || []).map(function (k) {
        return $("<span class='ms-check'>").text(titles[k] || k);
      })));
    }

    $b.append($("<h4>").text("Everything recorded in AVNI, newest first"));
    if (!h.timeline.length) $b.append($("<p class='ms-note'>").text("No AVNI records are stored for this household in the survey tables yet."));
    const $events = $("<ul class='ms-events'>");
    h.timeline.forEach(function (e) {
      const $e = $("<li class='ms-event'>").toggleClass("is-off", e.cancelled || e.scheduled);
      const when = e.date ? day(e.date) : (e.scheduled ? "scheduled" : "");
      $e.append($("<div class='ms-event-head'>").append(
        $("<strong>").text(e.title + (e.cancelled ? " (cancelled)" : "")), $("<span>").text(when)));
      if (e.fields.length || e.photos.length) {
        const $d = $("<details>").append($("<summary>").text(
          e.fields.length + " answers" + (e.photos.length ? ", " + e.photos.length + " photos" : "")));
        $d.append(kv(e.fields));
        if (e.photos.length) $d.append(photoLinks(e.photos));
        $e.append($d);
      }
      $events.append($e);
    });
    $b.append($events);

    if (h.deliveries.length) {
      $b.append($("<h4>").text("Challans listing this house"), miniTable(["Date", "Phase", "Houses", "Photos"],
        h.deliveries.map(function (d) { return [day(d.date), d.phase_name, d.houses.length, d.photos]; })));
    }
    if (h.invoices.length) {
      $b.append($("<h4>").text("Invoice lines"), miniTable(["Invoice", "Date", "Vendor", "Material", "Phase", "Share (₹)", "Paid"],
        h.invoices.map(function (l) { return [l.invoice, day(l.date), l.vendor, l.material, l.phase, l.amount, l.paid ? "Paid" : "Unpaid"]; })));
    }
    if (h.members) {
      $b.append($("<h4>").text("Family members"));
      if (h.members.length) {
        $b.append(miniTable(["Name", "Gender", "Age", "Programmes", "Programme visits"],
          h.members.map(function (m) { return [m.name, m.gender, m.age, m.programmes, m.visits]; })));
      } else {
        $b.append($("<p class='ms-note'>").text("No family members are recorded for this house."));
      }
    }
    $b.append($("<h4>").text("All mastersheet columns"));
    state.meta.groups.forEach(function (g) {
      if ((config.repeats || []).indexOf(g.key) !== -1) return;
      const pairs = g.columns.map(function (c) { return [c.title, row[c.data]]; }).filter(function (p) {
        return p[1] !== null && p[1] !== undefined && String(p[1]).trim() !== "";
      });
      if (!pairs.length || g.key === "house") return;
      $b.append($("<details>").append($("<summary>").text(g.title + " (" + pairs.length + ")"), kv(pairs)));
    });
  }

  function closeHouse() {
    state.house = null;
    $("#ms-drawer").removeClass("is-open").attr("aria-hidden", "true");
    $("#ms-scrim").removeClass("is-open");
    $("#ms-grid-view tbody tr").removeClass("is-open");
  }
  function stepHouse(by) {
    if (!state.house) return;
    const next = state.houses[state.houses.indexOf(state.house) + by];
    if (next !== undefined) openHouse(next);
  }
  $("#ms-drawer-close, #ms-scrim").on("click", closeHouse);
  $("#ms-drawer").on("click", "[data-step]", function () { stepHouse(Number($(this).attr("data-step"))); });
  $(document).on("keydown", function (e) {
    if (!state.house || $(e.target).is("input, select, textarea")) return;
    if (e.key === "Escape") closeHouse();
    if (e.key === "ArrowDown") { e.preventDefault(); stepHouse(1); }
    if (e.key === "ArrowUp") { e.preventDefault(); stepHouse(-1); }
  });

  /* ---- accounts, challans and members grids (server-side) --------------------------------------- */

  const sideRuns = {};
  function dropTable(selector) {
    if ($.fn.dataTable.isDataTable(selector)) $(selector).DataTable().destroy();
    $(selector).empty();
  }
  function sideGrid(selector, url, extra) {
    const run = (sideRuns[selector] || 0) + 1;
    sideRuns[selector] = run;
    dropTable(selector);
    const params = $.extend(scopeParams(), extra);
    $(selector).append($("<caption class='ms-side-skeleton' aria-busy='true'>").append(
      [1, 2, 3, 4, 5, 6].map(function () { return $("<span class='ms-bone ms-bone-row'>"); })));
    postJSON(url, $.extend({ draw: 0, start: 0, length: 1 }, params)).done(function (first) {
      if (sideRuns[selector] !== run) return;
      const keys = first.columns.map(function (col) { return col.data; });
      dropTable(selector);
      $(selector).DataTable({
        serverSide: true, processing: true, autoWidth: false, scrollX: true,
        lengthMenu: SIDE_LENGTHS, searchDelay: 400, order: [[0, "asc"]],
        dom: "<'ms-bar'f>rt<'ms-bar'ilp>", pageLength: pageLength(),
        columns: first.columns.map(function (col) {
          return { data: col.data, title: esc(col.title), defaultContent: "", render: render(col),
            className: col.data === "Household_number" || col.data === "house" ? "ms-fix1" : "" };
        }),
        ajax: function (d, callback) {
          postJSON(url, $.extend(compact(d, function (i) { return keys[i]; }), params)).done(callback).fail(function () {
            callback({ draw: d.draw, recordsTotal: 0, recordsFiltered: 0, data: [] });
          });
        },
        language: { search: "", searchPlaceholder: "Search", lengthMenu: "Show _MENU_ at a time", processing: "Loading…",
          emptyTable: "Nothing recorded for this slum yet.", zeroRecords: "Nothing matches." },
      });
    }).fail(function () {
      if (sideRuns[selector] !== run) return;
      dropTable(selector);
      $(selector).append($("<caption>").text("Could not load this list. Reload the page and try again."));
    });
  }
  function loadSide(kind) {
    const key = kind + ":" + state.slum.id + ":" + JSON.stringify(state.scope) + ":" + state.sub;
    if (state.side === key) return;
    state.side = key;
    if (kind === "members") return sideGrid("#ms-members", urls.members, {});
    $("#ms-account-tabs .ms-tab").each(function () { $(this).toggleClass("is-on", $(this).attr("data-grid") === state.sub); });
    $("#ms-account-note").text(state.sub === "challans"
      ? "One row per delivery in the Material Delivery Register. Invoices are matched by slum, phase and household; Monitored counts the listed households whose phase has a toilet monitoring visit."
      : "Each phase shows the delivery, its challans from the Material Delivery Register, the invoices covering the house, payment, and whether a toilet monitoring visit has covered it.");
    sideGrid("#ms-accounts", urls.accounts, { grid: state.sub });
  }
  $("#ms-account-tabs").on("click", "[data-grid]", function () {
    state.sub = $(this).attr("data-grid");
    loadSide("accounts");
  });

  /* ---- exports and actions ----------------------------------------------------------------- */

  function exportGrid(grid, keys, search, view) {
    const form = document.getElementById("ms-export-form");
    const households = grid === "households";
    form.slum.value = state.slum.id;
    form.grid.value = grid;
    form.keys.value = (keys || []).join("\n");
    form.view.value = view || (households && state.view ? state.view.key : "");
    form.from.value = state.scope.from;
    form.to.value = state.scope.to;
    form.houses.value = state.scope.houses;
    form.search.value = search || "";
    form.legend.value = households && !view ? state.legend.join(",") : "";
    form.forms.value = state.forms.join("\n");
    // "This view" also keeps the column filters and the sort of the grid as shown.
    const shown = households && !view ? state.query : null;
    form.filters.value = shown ? JSON.stringify(shown.filters || {}) : "";
    form.order.value = shown ? shown.order || "" : "";
    form.dir.value = shown ? shown.dir || "" : "";
    // The monitoring filter belongs to "this view" only; full and per-check downloads leave nobody out.
    const monitor = households && !view ? monitorParams() : { monitor: [], given_from: "", given_to: "" };
    form.monitor.value = monitor.monitor.join(",");
    form.given_from.value = monitor.given_from;
    form.given_to.value = monitor.given_to;
    form.submit();
  }
  function visibleKeys() {
    const keys = !state.grid ? state.columns.map(function (col) { return col.key; })
      : state.columns.map(function (col, i) { return state.grid.column(i).visible() && col.key ? col.key : null; });
    return keys.filter(function (k, i) { return k && keys.indexOf(k) === i; });
  }
  function sideSearch(selector) {
    return $.fn.dataTable.isDataTable(selector) ? $(selector).DataTable().search() : "";
  }

  /* "This view": whatever the open tab shows, with its search and filters. */
  function exportView() {
    if (state.tab === "accounts") return exportGrid(state.sub, [], sideSearch("#ms-accounts"));
    if (state.tab === "members") return exportGrid("members", [], sideSearch("#ms-members"));
    if (state.tab === "checks") return exportGrid("flagged", [], "");
    exportGrid("households", visibleKeys(), state.grid ? state.grid.search() : "");
  }

  const $actions = $("#ms-actions");
  $("#ms-actions-toggle").on("click", function (e) {
    e.stopPropagation();
    const open = !$actions.hasClass("is-open");
    $("#ms-download").removeClass("is-open");
    $("#ms-download-toggle").attr("aria-expanded", "false");
    $actions.toggleClass("is-open", open);
    $(this).attr("aria-expanded", open);
  });
  $(document).on("click", function () {
    $actions.removeClass("is-open");
    $("#ms-actions-toggle").attr("aria-expanded", "false");
  });
  $actions.on("click", "[data-popup]", function () {
    window.open($(this).attr("data-popup"), "_blank", "width=850,height=750");
  });
  const $download = $("#ms-download");
  $("#ms-download-toggle").on("click", function (e) {
    e.stopPropagation();
    const open = !$download.hasClass("is-open");
    $actions.removeClass("is-open");
    $("#ms-actions-toggle").attr("aria-expanded", "false");
    $download.toggleClass("is-open", open);
    $(this).attr("aria-expanded", open);
  });
  $(document).on("click", function () {
    $download.removeClass("is-open");
    $("#ms-download-toggle").attr("aria-expanded", "false");
  });
  $(document).on("click", "[data-export]", function () {
    const kind = $(this).attr("data-export");
    if (!state.slum) return;
    if (kind === "view") return exportView();
    if (kind === "gis") return gisDownload();
    if (kind === "accounts" || kind === "challans") return exportGrid(kind, [], state.tab === "accounts" && state.sub === kind ? sideSearch("#ms-accounts") : "");
    if (kind === "members") return exportGrid("members", [], state.tab === "members" ? sideSearch("#ms-members") : "");
    exportGrid(kind, [], "");
  });
  $actions.on("click", "[data-action]", function () {
    const action = $(this).attr("data-action");
    if (action === "refresh") load(state.slum, true);
    if (action === "upload") openDialog("#ms-upload");
    if (action === "sync") sync();
    if (action === "sponsor") sponsor();
  });
  function gisDownload() {
    $("#ms-gis-slum").val(state.slum.id);
    document.getElementById("ms-gis-form").submit();
  }

  function openDialog(id) {
    $(id).addClass("is-open").find(".ms-result").empty();
  }
  $(document).on("click", ".ms-dialog [data-close]", function () { $(this).closest(".ms-dialog").removeClass("is-open"); });

  $("#ms-upload-form").on("submit", function (e) {
    e.preventDefault();
    const file = document.getElementById("ms-upload-file").files[0];
    const $result = $("#ms-upload-result").empty();
    if (!file || !/\.(xls|xlsx)$/i.test(file.name)) {
      $result.append($("<p class='is-bad'>").text("Choose an .xls or .xlsx file first."));
      return;
    }
    const form = new FormData(this);
    form.append("slum_code", state.slum.id);
    $result.append($("<p>").text("Uploading…"));
    $.ajax({ type: "post", url: urls.upload, data: form, dataType: "json", contentType: false, processData: false })
      .done(function (response) {
        $result.empty();
        let updated = 0;
        let created = 0;
        $.each(response, function (key, value) {
          const n = Array.isArray(value) ? value.length : 0;
          if (key.indexOf("updated") !== -1) updated += n;
          else if (key.indexOf("newly") !== -1) created += n;
          else $result.append($("<p>").toggleClass("is-bad", /error/i.test(key)).text(key + ": " + (Array.isArray(value) ? value.join(", ") : value)));
        });
        $result.prepend($("<p>").text(updated + " records updated, " + created + " created."));
        load(state.slum, true);
      })
      .fail(function () { $result.empty().append($("<p class='is-bad'>").text("The upload failed. Check the file and try again.")); });
  });

  function sync() {
    $("#ms-updated").text("Syncing from AVNI…");
    $.getJSON(urls.sync, { slumname: state.slum.id }).done(function (data) {
      window.alert(data.msg || "Sync finished.");
      load(state.slum, true);
    }).fail(function () {
      window.alert("The sync could not run. Try again later.");
      $("#ms-updated").text("");
    });
  }

  function sponsor() {
    const houses = Object.keys(state.selected);
    if (!houses.length) return window.alert("Tick the households to assign first (the Tick column).");
    const blocked = houses.filter(function (h) { return state.selected[h] !== "Ready To Assign"; });
    if (blocked.length) {
      return window.alert("These households are not ready to assign a sponsor: " + blocked.join(", ") +
        ". Only completed, occupied houses with a factsheet and invoices for every phase are.");
    }
    $("#ms-sponsor-count").text(houses.length + " household" + (houses.length > 1 ? "s" : "") + " will get this sponsor.");
    openDialog("#ms-sponsor");
  }
  $(document).on("change", "#sponsor_name", function () {
    $.post(urls.projects, { id: this.value }).done(function (json) {
      const $p = $("#sponsor_project").empty().append($("<option>").val("0").text("---select---"));
      json.idArray.forEach(function (id, i) { $p.append($("<option>").val(id).text(json.nameArray[i])); });
    });
  });
  $("#ms-sponsor-form").on("submit", function (e) {
    e.preventDefault();
    const body = { records: Object.keys(state.selected), sponsor_id: $("#sponsor_name").val(),
      project_id: $("#sponsor_project").val(), quarter_id: $("#sponsor_quarter").val(), slum: state.slum.id };
    const $result = $("#ms-sponsor-result").empty();
    if ([body.sponsor_id, body.project_id, body.quarter_id].some(function (v) { return !v || v === "0"; })) {
      $result.append($("<p class='is-bad'>").text("Choose a sponsor, a project and a quarter."));
      return;
    }
    $.ajax({ type: "post", url: urls.sponsor, data: JSON.stringify(body), contentType: "json", dataType: "json" })
      .done(function (response) {
        $result.append($("<p>").text("Sponsor assigned."));
        Object.keys(response.not_ready || {}).forEach(function (house) {
          $result.append($("<p class='is-bad'>").text("House " + house + " is not fully verified: " + response.not_ready[house].join("; ")));
        });
        if (response.response) {
          $result.append($("<a class='ms-link' target='_blank' rel='noopener'>").attr("href", response.response).text("Open the sponsor project"));
        }
        state.selected = {};
        load(state.slum, true);
      })
      .fail(function (resp) {
        const message = (resp.responseJSON && resp.responseJSON.error) || resp.responseText || "The sponsor could not be assigned.";
        message.split("\n").forEach(function (line) { $result.append($("<p class='is-bad'>").text(line)); });
      });
  });

  /* ---- loading a slum ------------------------------------------------------------------------ */

  function loadSummary(fresh) {
    const request = $.getJSON(urls.data, $.extend(scopeParams(), { fresh: fresh ? "1" : "" }));
    return request.done(function (meta) {
      state.meta = meta;
      if (state.view) state.view.label = viewLabel(state.view.key);
      drawJourney();
      drawTabs();
      drawFilterChip();
      drawLegend();
      if (state.tab === "checks") drawChecks();
    });
  }

  function busy(on, slum) {
    $("#ms-slum-input").prop("disabled", on).val(slum ? slum.name : "");
    $("#ms-stop").prop("hidden", !on);
    $("#ms-slum-results").css("display", "none");
  }

  function load(slum, fresh) {
    const previous = state.slum;
    const firstLoad = !state.grid || !previous || String(previous.id) !== String(slum.id);
    state.slum = slum;
    state.side = null;
    if (state.pending) { const old = state.pending; state.pending = null; old.abort(); }
    closeHouse();
    busy(true, slum);
    if (firstLoad) {
      state.formGroups = [];
      $("#ms-start").prop("hidden", true);
      $("#ms-sheet").prop("hidden", true);
      $("#ms-skeleton").prop("hidden", false);
    } else {
      $("#ms-sheet").addClass("ms-busy");
    }
    state.loading = loadSummary(fresh);
    state.loading.always(function () {
      state.loading = null;
      busy(false, state.slum);
      $("#ms-skeleton").prop("hidden", true);
      $("#ms-sheet").removeClass("ms-busy");
    });
    state.loading.fail(function (resp, status) {
      if (status === "abort") {
        state.slum = firstLoad ? previous : state.slum;
        busy(false, state.slum);
        if (state.slum && state.grid) $("#ms-sheet").prop("hidden", false);
        else $("#ms-start").prop("hidden", false);
      }
    });
    state.loading.done(function (meta) {
      state.slum = meta.slum;
      $("#ms-place").empty().append($("<b>").text(meta.slum.name), document.createTextNode(
        " in " + [meta.slum.ew, meta.slum.aw, meta.slum.city].filter(Boolean).join(", ")));
      $("#ms-updated").text("Built " + meta.built);
      $("#ms-actions, #ms-download").prop("hidden", false);
      $("#ms-start").prop("hidden", true);
      $("#ms-sheet").prop("hidden", false);
      $("#ms-journey-title").text("Toilet journey in " + meta.slum.name);
      if (state.given.from === null) state.given.from = meta.monitoring_from || "";
      drawMonitor();
      if (firstLoad) {
        const wanted = state.forms.filter(function (k) {
          return (meta.forms || []).some(function (f) { return f.key === k; });
        });
        state.forms = [];
        $.when.apply($, wanted.map(function (k) { return addForm(k, true); })).always(function () {
          state.forms.sort(function (a, b) { return wanted.indexOf(a) - wanted.indexOf(b); });
          state.formGroups.sort(function (a, b) { return wanted.indexOf(a.key.slice(5)) - wanted.indexOf(b.key.slice(5)); });
          buildGrid();
          showTab(state.tab || "overview");
        });
      } else {
        state.grid.ajax.reload(null, false);
        if (state.tab === "accounts" || state.tab === "members") loadSide(state.tab);
      }
      remember();
    });
    state.loading.fail(function (resp, status) {
      if (status === "abort") return;
      const text = resp.status === 403 ? "You do not have access to this slum's city." : "This slum could not be loaded. Try again.";
      $("#ms-start").prop("hidden", false).empty().append($("<h2>").text(text));
    });
  }
  $("#ms-stop").on("click", function () { if (state.loading) state.loading.abort(); });
  $("#ms-slum-input").on("focus", function () { this.select(); });

  journeyHidden(window.localStorage.getItem("ms-journey-hidden") === "1");
  const index = window.SlumSearch.readIndex("ms-slum-index");
  window.SlumSearch.create({
    index: index, $input: $("#ms-slum-input"), $results: $("#ms-slum-results"), prefix: "ms-slum-search",
    onPick: function (row) {
      $("#ms-slum-results").css("display", "none");
      state.view = null;
      state.scope = { from: "", to: "", houses: "" };
      state.forms = [];
      state.formGroups = [];
      state.monitor = [];
      state.legend = [];
      state.counts = null;
      state.selected = {};
      state.given = { from: null, to: "" };
      $("#ms-from, #ms-to, #ms-houses").val("");
      drawFilterChip();
      load(row, false);
    },
  });
  const asked = new URLSearchParams(window.location.search);
  const first = asked.get("slum");
  if (first) {
    const row = index.filter(function (r) { return String(r.id) === first; })[0];
    if (row) {
      state.tab = asked.get("tab") || null;
      state.scope = { from: asked.get("from") || "", to: asked.get("to") || "", houses: asked.get("houses") || "" };
      $("#ms-from").val(state.scope.from);
      $("#ms-to").val(state.scope.to);
      $("#ms-houses").val(state.scope.houses);
      if (asked.get("view")) state.view = { key: asked.get("view"), label: asked.get("view") };
      state.forms = (asked.get("forms") || "").split(",").filter(Boolean);
      state.monitor = (asked.get("monitor") || "").split(",").filter(Boolean);
      if (asked.get("given_from") !== null) state.given = { from: asked.get("given_from"), to: asked.get("given_to") || "" };
      load(row, false);
    }
  }
})(jQuery);
