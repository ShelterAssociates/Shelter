/* Data verification: the check screen, the review pop-up and the buttons that open it on the other pages.
   Every value that came from the database goes through esc(). */
(function () {
  "use strict";

  var URLS = JSON.parse(document.getElementById("vf-urls").textContent);
  var CATEGORIES = JSON.parse(document.getElementById("vf-categories").textContent);
  var TOLD = JSON.parse(document.getElementById("vf-told").textContent);
  var STATE_NAMES = {
    waiting: "Waiting", verified: "Verified", rejected: "Sent back", sent_again: "Re-check",
    changed: "Changed in AVNI", withdrawn: "Withdrawn", ok: "Verified", exception: "Exception", missing: "Missing",
    not_due: "Not due yet", none: "None yet"
  };
  var QUESTIONS = {
    challan: "Do the number, date and phase match, and is every house below written on it?",
    challan_house: "Is this house written on the challan?",
    agreement: "Is this the signed agreement of this household?",
    factsheet: "Do the photos show this family and its completed toilet?",
    monitoring: "Does the photo show this household's toilet, and do the phases ticked fit what was given?"
  };
  var PHASES = { p1: "Phase 1", p2: "Phase 2", p3: "Door", st: "Septic tank" };

  // ---------- small helpers ----------

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function byId(id) { return document.getElementById(id); }

  function day(value) {
    var parts = String(value || "").slice(0, 10).split("-");
    return parts.length === 3 ? parts[2] + "-" + parts[1] + "-" + parts[0] : "";
  }

  function path(name, first, second) {
    var url = URLS[name].replace(/\/0(\.json|\/)/, "/" + encodeURIComponent(first) + "$1");
    return second === undefined ? url : url.replace(/\/0\/$/, "/" + encodeURIComponent(second) + "/");
  }

  function token() {
    var tag = document.querySelector("script[data-token]");
    return tag ? tag.getAttribute("data-token") : "";
  }

  var TIMEOUT = 45000;
  var MESSAGES = {
    0: "The server could not be reached. Check the internet connection and try again.",
    401: "You have been signed out. Reload the page and sign in again; nothing was saved.",
    403: "You are not allowed to do this.",
    404: "This is no longer there. Reload the list.",
    409: "This changed meanwhile. The page shows how it stands now.",
    429: "Many photos are being opened just now. Try again in a minute.",
    500: "Something went wrong on the server. Nothing was saved. Try again; if it happens again, tell the developer.",
    502: "AVNI did not answer. Try again in a minute.",
    timeout: "The server is taking too long. Try again; if it happens again, tell the developer."
  };

  // One request. Answers with the JSON body, or fails with {status, message, data}; never hangs and never takes a
  // login page (session ended) or an error page for a success.
  function api(method, url, body, keep) {
    var options = {
      method: method, keepalive: !!keep, credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest", "X-CSRFToken": token(), "Accept": "application/json" }
    };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    var timer, stop = window.AbortController ? new AbortController() : null;
    if (stop) { options.signal = stop.signal; timer = setTimeout(function () { stop.abort(); }, TIMEOUT); }
    return fetch(url, options).then(function (response) {
      clearTimeout(timer);
      var json = /json/.test(response.headers.get("Content-Type") || "");
      if (response.redirected || (!json && response.status < 400)) { throw { status: 401, message: MESSAGES[401] }; }
      return (json ? response.json() : Promise.resolve({})).catch(function () { return {}; }).then(function (data) {
        if (!response.ok) {
          var status = response.status >= 500 && response.status !== 502 ? 500 : response.status;
          throw { status: response.status, data: data, message: (data && data.error) || MESSAGES[status] || MESSAGES[500] };
        }
        return data;
      });
    }, function (error) {
      clearTimeout(timer);
      throw { status: 0, message: error && error.name === "AbortError" ? MESSAGES.timeout : MESSAGES[0] };
    });
  }

  function failure(error) {
    return (error && (error.message || (error.data && error.data.error))) || MESSAGES[500];
  }

  function problem(error, retry) {
    return '<div class="vf-problem" role="alert"><p>' + esc(failure(error)) + "</p>" +
      (retry ? '<button type="button" class="ph-btn ph-btn--sm" data-retry="' + retry + '">Try again</button>' : "") + "</div>";
  }

  function skeleton(kind, count) {
    var one = kind === "row" ? '<div class="vf-skel-row"><i class="vf-skel vf-skel--w58"></i><i class="vf-skel vf-skel--w82"></i><i class="vf-skel vf-skel--w44"></i></div>'
      : '<div class="vf-skel-sheet"><i class="vf-skel vf-skel--title"></i><i class="vf-skel vf-skel--w44"></i><div class="vf-skel-body"><i class="vf-skel vf-skel--photo"></i>' +
        '<div class="vf-cards"><i class="vf-skel vf-skel--card"></i><i class="vf-skel vf-skel--card"></i></div></div></div>';
    return '<div aria-busy="true" aria-label="Loading">' + new Array((count || 1) + 1).join(one) + '<p class="vf-skel-msg">' + (kind === "row" ? "Loading the list" : "Loading the papers") + "</p></div>";
  }

  function state(name, text) {
    return '<span class="vf-state vf-state--' + esc(name) + '"><i></i>' + esc(text || STATE_NAMES[name] || name) + "</span>";
  }

  function itemState(item) {
    if (!item) { return state("none"); }
    if (item.held) { return state("waiting", "Waits for the challan to come again"); }
    var text = STATE_NAMES[item.status] || item.status_name;
    if (item.status === "waiting" && item.level) { text = "Waiting for " + item.level.name; }
    return state(item.status, text) + (item.exception ? " " + state("exception") : "");
  }

  function typing(event) {
    return /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName);
  }

  // ---------- photos: signed by AVNI, a few at a time, the one being looked at first ----------

  var signedLinks = {}, photoJobs = [], photoRunning = 0, PARALLEL = 1;  // one AVNI request at a time

  function signed(itemId, raw, first) {
    return new Promise(function (resolve, reject) {
      var hit = signedLinks[raw];
      if (hit && Date.now() - hit.at < 90000) { resolve(hit.url); return; }
      var job = { item: itemId, raw: raw, resolve: resolve, reject: reject, tries: 0 };
      if (first) { photoJobs.unshift(job); } else { photoJobs.push(job); }
      pump();
    });
  }

  function pump() {
    while (photoRunning < PARALLEL && photoJobs.length) { runJob(photoJobs.shift()); }
  }

  function runJob(job) {
    photoRunning += 1;
    var next = function () { photoRunning -= 1; pump(); };
    api("GET", URLS.photo + "?item=" + job.item + "&u=" + encodeURIComponent(job.raw)).then(function (data) {
      signedLinks[job.raw] = { url: data.url, at: Date.now() };
      job.resolve(data.url);
      next();
    }, function (error) {
      if ((error.status === 429 || error.status === 502 || error.status === 0) && job.tries < 4) {
        job.tries += 1;
        setTimeout(function () { photoJobs.push(job); next(); }, 3000 * job.tries);
        return;
      }
      job.reject(error);
      next();
    });
  }

  // A tile shows a shimmer and "Loading photo" until its picture arrives, and "Try again" if it does not.
  function loadThumb(node) {
    var image = node.querySelector("img"), note = node.querySelector(".vf-photo-note");
    node.classList.add("is-loading");
    node.classList.remove("is-failed", "is-loaded");
    note.textContent = "Loading photo";
    signed(node.getAttribute("data-item"), node.getAttribute("data-raw")).then(function (url) {
      image.onload = function () { node.classList.remove("is-loading"); node.classList.add("is-loaded"); };
      image.onerror = function () {
        delete signedLinks[node.getAttribute("data-raw")];
        node.classList.remove("is-loading");
        node.classList.add("is-failed");
        note.textContent = "Did not load. Click to try again";
      };
      image.src = url;
    }, function (error) {
      node.classList.remove("is-loading");
      node.classList.add("is-failed");
      note.textContent = error.status === 403 ? "Not allowed" : "Did not load. Click to try again";
    });
  }

  var watcher = "IntersectionObserver" in window ? new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (entry.isIntersecting) { watcher.unobserve(entry.target); loadThumb(entry.target); }
    });
  }, { rootMargin: "200px" }) : null;

  function watchThumbs(root) {
    Array.prototype.forEach.call(root.querySelectorAll(".vf-photo[data-raw]:not(.is-loaded):not(.is-held)"), function (node) {
      if (watcher) { watcher.observe(node); } else { loadThumb(node); }
    });
  }

  // A held tile loads its row's photos and those of the next rows.
  document.addEventListener("click", function (event) {
    var tile = event.target.closest(".vf-photo.is-held");
    if (!tile) { return; }
    event.preventDefault();
    event.stopPropagation();
    var rows = Array.prototype.slice.call(document.querySelectorAll(".vf-record")), start = rows.indexOf(tile.closest(".vf-record"));
    rows.slice(Math.max(start, 0), Math.max(start, 0) + MORE_ROWS).forEach(function (row) {
      records.opened[row.getAttribute("data-vf-record")] = true;
      Array.prototype.forEach.call(row.querySelectorAll(".vf-photo.is-held"), function (held) {
        held.classList.remove("is-held");
        held.querySelector(".vf-photo-note").textContent = "Loading photo";
      });
    });
    watchThumbs(document);
  }, true);

  // A tile that failed is retried by clicking it, wherever it is on the page.
  document.addEventListener("click", function (event) {
    var tile = event.target.closest(".vf-photo.is-failed");
    if (!tile) { return; }
    event.preventDefault();
    event.stopPropagation();
    loadThumb(tile);
  }, true);

  // `inside` = the tile sits in another button (the pop-up's strip), so it must not be a button itself.
  function thumb(item, photo, stepIndex, extra, inside) {
    var tag = inside ? "span" : "button";
    return "<" + tag + (inside ? "" : ' type="button"') + ' class="vf-photo ' + (extra || "") + '" data-item="' + item.id + '" data-raw="' + esc(photo.url) +
      '" data-step="' + stepIndex + '" title="Open ' + esc(photo.q) + '"><img alt="' + esc(photo.q) + '"><em class="vf-photo-note">Loading photo</em><span>' +
      esc(side(photo.q)) + "</span></" + tag + ">";
  }

  function side(question) { return question.replace("Photo of Agreement - ", "").replace("Photo of Agreement", "Agreement"); }

  // ---------- what a checker compares, per kind ----------

  function factsOf(item) {
    var facts = item.facts, info = item.info, rows = [];
    if (item.kind === "challan") {
      rows.push(["Challan number", facts.number || "none"], ["Delivered on", day(facts.day) || "no date"],
        ["Phase", item.phase_name || "none"]);
      if (facts.materials && facts.materials.length) { rows.push(["Materials", facts.materials.join(", ")]); }
      if (info.comment) { rows.push(["Comment in AVNI", info.comment]); }
      if (info.same_challan && info.same_challan.length) { rows.push(["Same challan also entered for", info.same_challan.join(", ")]); }
      if (info.shared_with && info.shared_with.length) { rows.push(["Also entered in", info.shared_with.join("; ") + " (one challan for several slums)"]); }
    } else if (item.kind === "challan_house") {
      rows.push(["House", facts.house || "not known"], ["Head of household", facts.head || "not recorded"],
        ["Challan", (info.challan || "no number") + (info.challan_day ? ", " + day(info.challan_day) : "")],
        ["Phase", item.phase_name || "none"],
        ["Toilet form", facts.form_day ? "given on " + day(facts.form_day) : "not marked as given"],
        ["Agreement", info.agreement_day ? day(info.agreement_day) : "none recorded"]);
      if (info.extra_days) { rows.push(["Extra material", "given on " + info.extra_days.map(day).join(", ")]); }
      if (info.same_challan && info.same_challan.length) { rows.push(["Same challan also entered for", info.same_challan.join(", ")]); }
      if (info.comment) { rows.push(["Comment in AVNI", info.comment]); }
    } else if (item.kind === "agreement") {
      rows.push(["House", facts.house], ["Head of household", facts.head || "not recorded"],
        ["Agreement date", day(facts.day) || "no date"]);
      if (facts.cancelled) { rows.push([facts.written_off ? "Written off on" : "Cancelled on", day(facts.cancelled)]); }
      if (info.form) { rows.push(["Filled on", info.form]); }
    } else if (item.kind === "monitoring") {
      var answers = facts.answers || {}, given = info.given || {};
      rows.push(["House", facts.house], ["Head of household", facts.head || "not recorded"], ["Visit on", day(facts.day) || "no date"],
        ["Phases ticked", (facts.phases || []).map(function (phase) { return PHASES[phase]; }).join(", ") || "none"],
        ["Given", Object.keys(given).sort().map(function (phase) { return PHASES[phase] + " " + day(given[phase]); }).join(", ") || "nothing yet"]);
      ["Construction stage ?", "Toilet in Use ?", "Is any repair required?", "Is the toilet connected?", "Issue details", "Name of Surveyor", "Remarks"]
        .forEach(function (name) { if (answers[name]) { rows.push([name.replace(" ?", "").replace("?", ""), answers[name]]); } });
    } else {
      rows.push(["House", facts.house], ["Head on the factsheet", facts.head || "not recorded"],
        ["Head on the registration", info.registered_head || "not recorded"],
        ["Factsheet filled on", day(info.day) || "no date"],
        ["Toilet completed", info.completed ? day(info.completed) : "not marked as completed"]);
    }
    rows.push(["Slum", item.slum], ["Filled by", (item.uploaded_by || "not recorded") + (item.uploaded_on ? ", " + item.uploaded_on : "")]);
    return rows;
  }

  function factsHtml(item, full) {
    return '<dl class="vf-facts">' + factsOf(item).filter(function (row) { return full || row[0] !== "Slum"; }).map(function (row) {
      return "<dt>" + esc(row[0]) + "</dt><dd>" + esc(row[1]) + "</dd>";
    }).join("") + "</dl>";
  }

  function historyHtml(history) {
    if (!history || !history.length) { return ""; }
    return '<ul class="vf-history">' + history.map(function (event) {
      var lines = "";
      if (event.category) { lines += "<p>" + esc(event.category) + "</p>"; }
      if (event.wrong.length) { lines += "<p>Wrong: " + esc(event.wrong.join("; ")) + "</p>"; }
      if (event.comment) { lines += "<p>" + esc(event.comment) + "</p>"; }
      event.changes.forEach(function (change) {
        lines += '<p class="vf-change">' + esc(change.field) + ": <s>" + esc(change.before) + "</s> &rarr; " + esc(change.after) + "</p>";
      });
      return "<li><b>" + esc(event.kind_name) + "</b> <small>· " + esc(event.who) + (event.level ? ", " + esc(event.level) : "") +
        " · " + esc(event.when) + "</small>" + lines + "</li>";
    }).join("") + "</ul>";
  }

  // The notes people left on the papers of a step: they are read by everyone, whoever's turn it is.
  function notesHtml(items) {
    var rows = [];
    items.forEach(function (item) {
      (item.notes || []).forEach(function (note) {
        rows.push("<li>" + (items.length > 1 && item.kind !== "challan" ? "<b>House " + esc(item.house || "?") + (item.kind === "agreement" ? ", agreement" : "") + "</b> " : "") +
          esc(note.comment) + "<small>" + esc([note.who, note.level, note.when].filter(Boolean).join(" · ")) + "</small></li>");
      });
    });
    return rows.length ? '<div class="vf-notes"><b>' + (rows.length === 1 ? "1 note" : rows.length + " notes") + "</b><ul>" + rows.join("") + "</ul></div>" : "";
  }

  // ---------- steps: what is decided together ----------
  // A challan and the houses written on it are one step; each house's agreement is a step after it. The agreements
  // are checked here too, but they are not counted as the challan's work (the Agreements list counts them).

  var PAGE = 2;  // photos side by side

  function newStep(title, sub, items, house) {
    return { title: title, sub: sub, items: items, house: house, viewed: {}, seen: false };
  }

  function stepsOf(bundle) {
    var item = bundle.item, where = item.slum;
    if (item.kind !== "challan") {
      return [newStep("House " + (item.house || "?"), [item.facts.head, item.kind_name, where].filter(Boolean).join(" · "), [item], item.household_uuid)];
    }
    var steps = [newStep(item.label, [item.phase_name, where].filter(Boolean).join(" · "),
      [item].concat(bundle.houses.map(function (house) { return house.line; }).filter(Boolean)), null)];
    bundle.houses.forEach(function (house) {
      if (house.agreement) {
        steps.push(newStep("House " + (house.number || "?"), [house.head, "Agreement", where].filter(Boolean).join(" · "), [house.agreement], house.uuid));
      }
    });
    return steps;
  }

  function photosOf(step) { return step.items[0].photos; }
  function pagesOf(step) { return Math.max(Math.ceil(photosOf(step).length / PAGE), 1); }
  function mine(step) { return step.items.filter(function (item) { return item.can.decide; }); }
  function stopped(item) { return !item.passed_as_exception && item.findings.some(function (finding) { return finding.stop; }); }
  // A challan that cannot be verified as it is holds back its houses too: they are checked on that paper.
  // `can.blocked`: its level asks for something first (monitoring, agreements); it can be sent back meanwhile.
  function ready(step) {
    var head = step.items[0];
    if (head.kind === "challan" && head.can.decide && (stopped(head) || head.can.blocked)) { return []; }
    return mine(step).filter(function (item) { return !stopped(item) && !item.can.blocked; });
  }
  function remarks(step) { return ready(step).filter(function (item) { return item.findings.length; }); }
  function allSeen(step) { return photosOf(step).every(function (photo, index) { return step.viewed[index]; }); }
  function stepState(step) {
    if (step.items.every(function (item) { return item.status === "verified" || (item.status === "waiting" && item.past_my_level && !item.can.decide); })) { return "verified"; }
    var states = step.items.map(function (item) { return item.status; });
    return ["rejected", "sent_again", "changed", "waiting"].filter(function (name) { return states.indexOf(name) >= 0; })[0] || states[0];
  }

  // ---------- the review pop-up ----------

  var viewer = {
    node: byId("vf-viewer"), steps: [], slides: [], index: 0, mode: "view", target: null, zoom: 1, turn: 0, focused: 0,
    open: false, busy: false, hooks: {}, returnTo: null, draft: "", house: undefined, pending: null
  };
  // The page shell stacks its own layers; the pop-ups must sit above all of them.
  document.body.appendChild(viewer.node);

  function openViewer(steps, startStep, hooks) {
    viewer.steps = steps;
    viewer.slides = [];
    steps.forEach(function (step, index) {
      for (var page = 0; page < pagesOf(step); page += 1) { viewer.slides.push({ step: index, page: page }); }
    });
    viewer.hooks = hooks || {};
    viewer.returnTo = document.activeElement;
    viewer.open = true;
    viewer.house = undefined;
    viewer.node.classList.add("is-open");
    document.body.style.overflow = "hidden";
    show(slideOf(startStep || 0));
    viewer.node.focus();
  }

  function closeViewer() {
    if (!viewer.open) { return; }
    viewer.open = false;
    viewer.node.classList.remove("is-open");
    document.body.style.overflow = "";
    byId("vf-photos").innerHTML = "";
    if (viewer.returnTo && viewer.returnTo.focus) { viewer.returnTo.focus(); }
    if (viewer.hooks.closed) { viewer.hooks.closed(); }
  }

  function slideOf(stepIndex) {
    for (var position = 0; position < viewer.slides.length; position += 1) {
      if (viewer.slides[position].step === stepIndex) { return position; }
    }
    return 0;
  }

  function current() { return viewer.steps[viewer.slides[viewer.index].step]; }

  function show(position) {
    viewer.index = position;
    viewer.mode = "view";
    viewer.draft = "";
    viewer.zoom = 1;
    viewer.turn = 0;
    viewer.focused = 0;
    drawStage();
    drawPanel();
    drawStrip();
    var key = current().house;
    if (viewer.house !== undefined && viewer.house !== key) { flash(byId("vf-banner")); flash(byId("vf-panel-head")); }
    viewer.house = key;
    fetchAhead();
  }

  // The next step's photos are fetched while this one is read, so Verify moves on without a wait.
  function fetchAhead() {
    var slide = viewer.slides[viewer.index + 1];
    if (!slide) { return; }
    var step = viewer.steps[slide.step];
    photosOf(step).slice(slide.page * PAGE, (slide.page + 1) * PAGE).forEach(function (photo) {
      signed(step.items[0].id, photo.url).then(function (url) { new Image().src = url; }, function () {});
    });
  }

  function flash(node) {
    node.classList.remove("is-new");
    void node.offsetWidth;
    node.classList.add("is-new");
  }

  function go(by) {
    var target = viewer.index + by;
    if (target >= 0 && target < viewer.slides.length) { show(target); }
  }

  function drawStage() {
    var slide = viewer.slides[viewer.index], step = current(), photos = photosOf(step);
    var houses = viewer.steps.map(function (other) { return other.house; }).filter(function (house, index, all) { return house && all.indexOf(house) === index; });
    var place = step.house && houses.length > 1 ? "Household " + (houses.indexOf(step.house) + 1) + " of " + houses.length : "";
    byId("vf-banner").innerHTML = "<b>" + esc(step.title) + "</b>" + houseCount(step.items[0]) + "<span>" + esc(step.sub) + "</span><small>" +
      esc([step.items[0].kind_name, place, pagesOf(step) > 1 ? "Page " + (slide.page + 1) + " of " + pagesOf(step) : ""].filter(Boolean).join(" \u00b7 ")) + "</small>";
    byId("vf-prev").disabled = viewer.index === 0;
    byId("vf-next").disabled = viewer.index === viewer.slides.length - 1;
    var holder = byId("vf-photos"), from = slide.page * PAGE, asked = viewer.index;
    holder.innerHTML = "";
    if (!photos.length) { holder.innerHTML = '<div class="vf-shot"><p>There is no photo for this.</p></div>'; return; }
    photos.slice(from, from + PAGE).forEach(function (photo, offset) {
      var shot = document.createElement("div");
      shot.className = "vf-shot";
      shot.setAttribute("data-shot", offset);
      shot.innerHTML = '<p class="vf-loading"><i class="vf-spin"></i>Loading the photo</p>';
      holder.appendChild(shot);
      signed(step.items[0].id, photo.url, true).then(function (url) {
        if (!viewer.open || viewer.index !== asked) { return; }
        var image = new Image();
        image.alt = photo.q;
        image.onload = function () {
          if (viewer.index !== asked) { return; }
          shot.innerHTML = "";
          shot.appendChild(image);
          var label = document.createElement("span");
          label.textContent = side(photo.q);
          shot.appendChild(label);
          step.viewed[from + offset] = true;
          fit();
          if (viewer.mode === "view") { keepDraft(); drawFoot(); }
        };
        image.onerror = function () {
          delete signedLinks[photo.url];
          if (viewer.index === asked) { shot.innerHTML = '<p>The photo did not load.<br><button type="button" class="ph-btn ph-btn--sm" data-reload="1">Try again</button></p>'; }
        };
        image.src = url;
      }, function (error) {
        if (viewer.index === asked) { shot.innerHTML = "<p>" + esc(failure(error)) + '<br><button type="button" class="ph-btn ph-btn--sm" data-reload="1">Try again</button></p>'; }
      });
    });
  }

  function fit() {
    Array.prototype.forEach.call(byId("vf-photos").children, function (shot, index) {
      var image = shot.querySelector("img"), focused = index === viewer.focused;
      if (!image) { return; }
      var zoomed = focused ? viewer.zoom : 1, turn = focused ? viewer.turn : 0, turned = turn % 180 !== 0;
      var width = turned ? image.naturalHeight : image.naturalWidth, height = turned ? image.naturalWidth : image.naturalHeight;
      if (!width || !height) { return; }
      var scale = Math.min((shot.clientWidth - 8) / width, (shot.clientHeight - 8) / height) * zoomed;
      image.style.width = Math.round(image.naturalWidth * scale) + "px";
      image.style.height = Math.round(image.naturalHeight * scale) + "px";
      image.style.transform = turn ? "rotate(" + turn + "deg)" : "";
      shot.classList.toggle("is-focused", focused && byId("vf-photos").children.length > 1 && (viewer.zoom !== 1 || viewer.turn !== 0));
    });
  }

  function zoom(how) {
    if (how === "in") { viewer.zoom = Math.min(viewer.zoom * 1.4, 6); }
    if (how === "out") { viewer.zoom = Math.max(viewer.zoom / 1.4, 1); }
    if (how === "reset") { viewer.zoom = 1; viewer.turn = 0; }
    if (how === "turn") { viewer.turn = (viewer.turn + 90) % 360; }
    fit();
  }

  function drawStrip() {
    var active = viewer.slides[viewer.index].step;
    byId("vf-strip").innerHTML = viewer.steps.map(function (step, position) {
      var item = step.items[0], name = step.title + (item.kind === "factsheet" ? " factsheet" : item.kind === "monitoring" ? " monitoring" : "");
      var tiles = photosOf(step).slice(0, 2).map(function (photo) { return thumb(item, photo, position, "vf-photo--strip", true); }).join("") ||
        '<span class="vf-photo vf-photo--strip vf-photo--none">No photo</span>';
      return '<button type="button" data-step="' + position + '" class="vf-strip-step' + (position === active ? " is-current" : "") + '">' +
        '<span class="vf-strip-photos">' + tiles + '</span><span class="vf-strip-name vf-state--' + esc(stepState(step)) + '"><i></i>' + esc(name) + "</span></button>";
    }).join("");
    watchThumbs(byId("vf-strip"));
    var button = byId("vf-strip").querySelector(".is-current");
    if (button && button.scrollIntoView) { button.scrollIntoView({ block: "nearest", inline: "nearest" }); }
  }

  function drawPanel() {
    var step = current(), item = step.items[0], lines = step.items.slice(1);
    byId("vf-viewer-title").textContent = step.title;
    byId("vf-viewer-sub").textContent = step.sub;
    var html = '<p class="vf-question">' + esc(lines.length ? QUESTIONS.challan : item.kind === "challan" ? "Does the paper match what was entered?" : QUESTIONS[item.kind]) + "</p>";
    html += recheckHtml(item);
    html += factsHtml(item);
    item.findings.forEach(function (finding) { html += '<p class="vf-remark">' + esc(finding.text) + "</p>"; });
    if (lines.length) {
      html += '<p class="vf-count">' + houseCount(item) + houseWhere(item) + "</p>" + '<ul class="vf-onlist">' + lines.map(function (line) {
        return "<li><b>" + esc(line.house || "?") + '</b><span class="vf-name">' + esc(line.facts.head || "Head not recorded") +
          line.findings.map(function (finding) { return '<br><span class="vf-remark">' + esc(finding.text) + "</span>"; }).join("") + "</span>" +
          (line.can.decide ? '<button type="button" class="vf-link" data-wrong="' + line.id + '">Not on it</button>' : itemState(line)) + "</li>";
      }).join("") + "</ul>";
    }
    html += '<p class="vf-where">' + itemState(item) + '<a class="vf-link" href="' + esc(item.avni_url) + '" target="_blank" rel="noopener">Open in AVNI</a></p>' + (item.in_avni ? '<p class="vf-filler">' + esc(avniWords(item)) + "</p>" : "") + notesHtml(step.items);
    if (item.history) { html += "<details><summary>History (" + item.history.length + ")</summary>" + historyHtml(item.history) + "</details>"; }
    byId("vf-panel-body").innerHTML = html;
    drawFoot();
  }

  function houseCount(item) {
    return item.kind === "challan" && item.house_count ? "<b>" + item.house_count + (item.house_count === 1 ? " house" : " houses") + "</b>" : "";
  }

  // One paper can serve several slums; the count is of this slum's entry.
  function houseWhere(item) { return (item.info.shared_with || []).length ? " of this slum on this challan" : " on this challan"; }

  // A paper uploaded again after it was sent back: why it went back, and what the field team changed.
  function recheckHtml(item) {
    var again = item.recheck;
    if (item.saved_again) {
      return '<p class="vf-remark">Saved again in AVNI on ' + esc(item.saved_again) + ", but nothing that is checked changed.</p>";
    }
    if (!again) { return ""; }
    return '<div class="vf-recheck"><b>Re-check.</b> Sent back on ' + esc(again.sent_back_on) + " by " + esc(again.by) +
      (again.wrong.length ? ": " + esc(again.wrong.join("; ")) : "") + (again.comment ? ". " + esc(again.comment) : "") + "." +
      (again.again_on ? "<br>Uploaded again on " + esc(again.again_on) + "." : "") +
      (again.same_photo ? '<br><span class="vf-remark">The photo is the same one that was sent back.</span>' : "") +
      again.changes.map(function (change) { return '<br><span class="vf-change">' + esc(change.field) + ": <s>" + esc(change.before) + "</s> &rarr; " + esc(change.after) + "</span>"; }).join("") +
      "</div>";
  }

  function total(count) { return viewer.steps.reduce(function (sum, step) { return sum + count(step); }, 0); }
  function photosLeft() {
    return total(function (step) { return ready(step).length ? photosOf(step).filter(function (photo, index) { return !step.viewed[index]; }).length : 0; });
  }

  function target() {
    var step = current(), chosen = step.items.filter(function (item) { return String(item.id) === String(viewer.target); })[0];
    if (!chosen && (viewer.mode === "note" || (viewer.mode === "reject" && step.items[0].can.decide))) { return step.items[0]; }
    return chosen || mine(step)[0] || step.items[0];
  }

  function targetHtml(step) {
    var choices = mine(step);
    if (viewer.mode === "reject" && (step.items[0].can.decide || choices.length < 2)) {
      var item = target(), notOn = item.kind === "challan_house" && step.items[0].can.decide;
      return '<p class="vf-filler">Send back: <b>' + esc(notOn ? "House " + (item.house || "?") + ", not on this challan" : item.label) + "</b></p>";
    }
    if (choices.length < 2) { return ""; }
    return '<label class="vf-label" for="vf-target">' + (viewer.mode === "reject" ? "Send back" : "Exception for") + '</label><select class="vf-select" id="vf-target">' + choices.map(function (item) {
      return '<option value="' + item.id + '"' + (item === target() ? " selected" : "") + ">" + esc(item.label) + "</option>";
    }).join("") + "</select>";
  }

  function drawFoot() {
    var step = current(), item = target(), html = "", mode = viewer.mode;
    var message = '<p class="vf-msg" id="vf-msg" role="alert"></p>';
    var box = function (hint) { return '<textarea class="vf-comment" id="vf-comment" placeholder="' + hint + '">' + esc(viewer.draft) + "</textarea>"; };
    var buttons = function (what, text) {
      return message + '<div class="vf-actions"><button type="button" class="ph-btn" data-do="back">Cancel</button>' +
        '<button type="button" class="ph-btn ph-btn--primary" data-do="' + what + '">' + text + "</button></div>";
    };
    if (mode === "reject") {
      html = '<p class="vf-filler">Filled by <b>' + esc(item.uploaded_by || "not recorded") + "</b>" + (item.uploaded_on ? " on " + esc(item.uploaded_on) : "") +
        ". " + esc(TOLD) + "</p>" + targetHtml(step) +
        '<span class="vf-label">What is wrong? Switch on each problem</span><div class="vf-reasons">' + item.points.map(function (point) {
        return '<label class="vf-switch"><input type="checkbox" data-point="' + esc(point.code) + '"><i></i>' + esc(point.text) + "</label>";
      }).join("") + '</div><label class="vf-label" for="vf-comment">Anything else? Type it here</label>' +
        box(item.points.length ? "Optional when a problem is switched on" : "What should they correct?") +
        buttons("reject", 'Send back<span class="vf-key">Ctrl+Enter</span>');
    } else if (mode === "exception") {
      html = targetHtml(step) + '<label class="vf-label" for="vf-category">Why is this an exception?</label><select class="vf-select" id="vf-category"><option value="">Choose</option>' +
        CATEGORIES.map(function (pair) { return '<option value="' + esc(pair[0]) + '">' + esc(pair[1]) + "</option>"; }).join("") + "</select>" +
        box("Reason for the exception (needed)") + buttons("exception", "Verify with exception");
    } else if (mode === "confirm") {
      var pending = viewer.pending || [];
      html = '<p class="vf-confirm"><b>Verify these papers?</b> Switch off any you do not want to verify now.</p><ul class="vf-pick">' +
        pending.map(function (one, position) {
          var name = paperName(one);
          return '<li><label class="vf-switch vf-switch--plain"><input type="checkbox" data-pick="' + position + '" checked><i></i>' +
            esc(name.charAt(0).toUpperCase() + name.slice(1)) + "</label></li>";
        }).join("") + "</ul>" + message + '<div class="vf-actions"><button type="button" class="ph-btn" data-do="back">Cancel</button>' +
        '<button type="button" class="ph-btn ph-btn--primary" data-do="confirm" id="vf-pick-go">Verify ' + pending.length +
        ' switched on<span class="vf-key">Enter</span></button></div>';
    } else if (mode === "note") {
      html = '<p class="vf-filler">Everyone who can open this paper reads the note. It changes nothing else.</p>' + box("Note for the team") + buttons("note", "Save the note");
    } else if (mode === "reopen") {
      html = box("Why is this reopened? (needed)") + buttons("reopen", "Reopen");
    } else {
      var own = mine(step), can = ready(step), all = total(function (other) { return ready(other).length; }), left = photosLeft();
      if (!own.length) {
        html += '<p class="vf-note">' + esc(step.items[0].can.why || (step.items[0].status === "rejected" ? "Sent back to the field team." : "Nothing is waiting for you here.")) + "</p>";
      } else if (!can.length) {
        html += '<p class="vf-note">' + esc(step.items[0].can.blocked ? step.items[0].can.blocked + " You can send it back or add a note." :
          "This cannot be verified as it is. Reject it, or use the three dots for an exception.") + "</p>";
      } else if (remarks(step).length) {
        html += '<label class="vf-switch vf-switch--plain"><input type="checkbox" id="vf-seen"' + (step.seen ? " checked" : "") + "><i></i>I have read the remarks above</label>";
      }
      html += message + '<div class="vf-actions">';
      if (own.length) {
        html += '<button type="button" class="ph-btn ph-btn--primary" data-do="verify"' + (can.length ? "" : " disabled") + '>Verify<span class="vf-key">V</span></button>' +
          '<button type="button" class="ph-btn" data-do="reject-mode">Reject<span class="vf-key">R</span></button>';
      } else {
        html += '<button type="button" class="ph-btn" data-do="next">Next<span class="vf-key">&rarr;</span></button>' +
          '<button type="button" class="ph-btn" data-do="note-mode">Add a note<span class="vf-key">N</span></button>';
      }
      html += '<button type="button" class="ph-btn vf-more" data-do="menu" aria-haspopup="true" aria-label="More actions">&#8943;</button><div class="vf-menu" id="vf-menu">' +
        (own.some(function (one) { return one.can.exception; }) ? '<button type="button" data-do="exception-mode">Verify with exception</button>' : "") +
        (own.length ? '<button type="button" data-do="note-mode">Add a note<span class="vf-key">N</span></button>' : "") +
        (item.can.reopen ? '<button type="button" data-do="reopen-mode">Reopen</button>' : "") +
        (item.house ? '<a href="' + esc(path("household", item.slum_id, item.house)) + '">Open the household file</a>' : "") +
        (item.desk_url ? '<a href="' + esc(item.desk_url) + '" target="_blank" rel="noopener">Correct in the Sanitation desk</a>' : "") + "</div></div>";
      if (viewer.steps.length > 1 && all > 1) {
        html += '<button type="button" class="ph-btn vf-big" data-do="all">' + (left ? "Verify all: " + left + (left === 1 ? " photo" : " photos") + " still to look at" :
          "Verify all: challan, houses and agreements (" + all + ")") + '<span class="vf-key">A</span></button>';
      }
      html += '<p class="vf-keys">&larr; &rarr; photos' + (own.length ? " &middot; V verify &middot; R reject" + (viewer.steps.length > 1 ? " &middot; A all" : "") : " &middot; N note") + " &middot; Esc close</p>";
    }
    byId("vf-panel-foot").innerHTML = html;
  }

  function keepDraft() {
    var box = byId("vf-comment"), tick = byId("vf-seen");
    if (box) { viewer.draft = box.value; }
    if (tick) { current().seen = tick.checked; }
  }

  function setMode(mode, wrong) {
    keepDraft();
    viewer.target = wrong || null;
    viewer.mode = mode;
    drawFoot();
    var box = byId(mode === "exception" ? "vf-category" : "vf-comment");
    if (box) { box.focus(); }
  }

  function cancelMode() { viewer.draft = ""; viewer.mode = "view"; viewer.target = null; viewer.pending = null; drawFoot(); viewer.node.focus(); }
  function say(text) { var line = byId("vf-msg"); if (line) { line.className = "vf-msg"; line.textContent = text; } }

  function replaceItem(fresh) {
    viewer.steps.forEach(function (step) {
      step.items.forEach(function (item, index) { if (item.id === fresh.id) { step.items[index] = fresh; } });
    });
    if (viewer.hooks.changed) { viewer.hooks.changed(fresh); }
  }

  // A challan that waits for its agreements can go on when they are verified in the same pop-up.
  function askAgain() {
    var step = viewer.steps[0], head = step && step.items[0];
    if (!head || head.kind !== "challan" || !head.can.blocked) { return; }
    api("GET", path("item", head.id)).then(function (bundle) {
      if (viewer.steps[0] !== step) { return; }
      replaceItem(bundle.item);
      if (viewer.open && viewer.mode === "view" && !viewer.busy) { drawPanel(); drawStrip(); }
    }, function () { return null; });
  }

  function advance() {
    var count = viewer.steps.length, now = viewer.slides[viewer.index].step;
    for (var offset = 0; offset < count; offset += 1) {
      var position = (now + offset) % count;
      if (mine(viewer.steps[position]).length) {
        if (offset === 0) { viewer.mode = "view"; viewer.draft = ""; viewer.target = null; drawPanel(); drawStrip(); } else { show(slideOf(position)); }
        viewer.node.focus();
        return;
      }
    }
    var done = viewer.hooks.done;
    viewer.hooks.closed = null;
    closeViewer();
    if (done) { done(); }
  }

  // The server holds the houses of a challan that is sent back; the open pop-up shows the same.
  function holdHouses(challan) {
    viewer.steps.forEach(function (step) {
      if (step.items[0].id !== challan.id) { return; }
      step.items.slice(1).forEach(function (line) {
        if (["waiting", "sent_again", "changed"].indexOf(line.status) !== -1) {
          line.held = true;
          line.can = { decide: false, why: "Waits for the challan to come again", exception: false, reopen: false };
        }
      });
    });
  }

  function working(on) {
    viewer.busy = on;
    Array.prototype.forEach.call(byId("vf-panel-foot").querySelectorAll("button"), function (button) { button.disabled = on; });
    if (on) { say(""); var line = byId("vf-msg"); if (line) { line.className = "vf-msg vf-msg--busy"; line.innerHTML = '<i class="vf-spin vf-spin--dark"></i>Saving'; } }
  }

  // Before an agreement is verified: a last question, and how long the team may enter an older delivery date in AVNI.
  // Calls go(days) when the checker agrees; papers without an agreement go straight on.
  function sure(items, go) {
    var papers = items.filter(function (item) { return item.kind === "agreement"; });
    if (!papers.length) { go(0); return; }
    var most = Math.max.apply(null, papers.map(function (item) { return item.can.days || 0; }));
    var houses = papers.map(function (item) { return item.house || "?"; }).join(", "), choices = "", day;
    for (day = 1; day <= most; day += 1) { choices += '<option value="' + day + '">Yes, allow it for ' + day + (day === 1 ? " day" : " days") + "</option>"; }
    Swal.fire({
      icon: "question", title: "Verify the agreement of house " + esc(houses) + "?",
      html: "<p>Have you checked the signed agreement and its photos? After this the team can enter material, construction and completion for " + (papers.length > 1 ? "these houses" : "this house") + ".</p>" +
        (most ? '<label class="vf-label" for="vf-days">Did material reach the house before ' + esc(papers[0].can.oldest_day) + '?</label><select class="vf-select" id="vf-days">' +
          '<option value="">Choose</option><option value="0">No, the usual delivery date rule is enough</option>' + choices + "</select>" +
          '<p class="vf-filler">The form takes only today or the previous working day. With "Yes" the team can enter the real, older date until those days are over.</p>' : ""),
      showCancelButton: true, reverseButtons: true, cancelButtonText: "Cancel", confirmButtonText: "Yes, I checked it. Verify",
      confirmButtonColor: "#3d6a96", cancelButtonColor: "#8a939c", customClass: { container: "vf-swal" },
      willOpen: function (popup) { popup.style.fontSize = "15px"; },
      preConfirm: function () {
        var box = byId("vf-days");
        if (box && box.value === "") { Swal.showValidationMessage("Choose about the delivery date first."); return false; }
        return { days: box ? Number(box.value) : 0 };
      }
    }).then(function (answer) { if (answer.isConfirmed) { go(answer.value.days); } else if (viewer.open) { viewer.node.focus(); } });
  }

  // The decision is saved; AVNI is told after it, one agreement at a time, so nobody waits for AVNI.
  function tellAvni(items) {
    var due = items.filter(function (item) { return item && item.in_avni && !item.in_avni.sent; }), item = due[0];
    if (!item) { return; }
    notice("Writing the agreement of house " + (item.house || "?") + " to AVNI");
    api("POST", path("avni", item.id), {}, true).then(function (data) {
      replaceItem(data.item);
      if (viewer.open && viewer.mode === "view" && !viewer.busy) { keepDraft(); drawPanel(); }
      notice(avniWords(data.item, "House " + (item.house || "?") + ". "));
      tellAvni(due.slice(1));
    }, function () { notice("AVNI was not told about house " + (item.house || "?") + " yet. It is tried again every night."); });
  }

  function avniWords(item, start) {
    var told = item.in_avni;
    if (!told) { return ""; }
    return (start || "") + (told.sent ? "In AVNI: " + told.state + (told.until ? ". Older delivery dates allowed until " + told.until : "") :
      "Not yet in AVNI: " + told.state + ". " + (told.error ? told.error + ". " : "") + "It is tried again every night.");
  }

  function verifyItems(items) { sure(items, function (days) { sendVerify(items, days); }); }

  function sendVerify(items, days) {
    working(true);
    api("POST", URLS.verify, { comment: "", days: days, items: items.map(function (item) {
      return { id: item.id, fingerprint: item.fingerprint, step_order: item.step_order, seen: item.findings.map(function (finding) { return finding.code; }) };
    }) }).then(function (data) {
      working(false);
      var refused = data.results.filter(function (result) { return result.error; });
      data.results.forEach(function (result) { if (result.item) { replaceItem(result.item); } });
      tellAvni(data.results.filter(function (result) { return !result.error; }).map(function (result) { return result.item; }));
      if (refused.length) {
        drawPanel(); drawStrip();
        say((refused.length > 1 ? refused.length + " were not saved. First: " : "") + (refused[0].item ? refused[0].item.label + ": " : "") + refused[0].error);
      } else {
        advance();
        if (viewer.open && items.some(function (one) { return one.kind === "agreement"; })) { askAgain(); }
      }
    }, function (error) { working(false); drawFoot(); say(failure(error)); });
  }

  function verifyStep() {
    var step = current(), items = ready(step);
    keepDraft();
    if (!items.length) { return; }
    if (!allSeen(step)) {
      say("Look at every photo first.");
      if (viewer.slides[viewer.index + 1] && viewer.slides[viewer.index + 1].step === viewer.slides[viewer.index].step) { go(1); }
      return;
    }
    if (remarks(step).length && !step.seen) { say("Switch on \"I have read the remarks above\" first (L)."); return; }
    verifyItems(items);
  }

  // Verify all asks first, listing every paper with a switch: the button covers many papers at once.
  function paperName(item) {
    if (item.kind === "challan_house") { return "house " + (item.house || "?"); }
    if (item.kind === "agreement") { return "the agreement of house " + (item.house || "?"); }
    return item.label;
  }
  function askToVerify(items) {
    viewer.pending = items;
    viewer.mode = "confirm";
    drawFoot();
    var yes = byId("vf-panel-foot").querySelector('[data-do="confirm"]');
    if (yes) { yes.focus(); }
  }

  function countPicked() {
    var go = byId("vf-pick-go");
    if (!go) { return; }
    var on = byId("vf-panel-foot").querySelectorAll("[data-pick]:checked").length;
    go.firstChild.nodeValue = "Verify " + on + " switched on";
    go.disabled = !on;
  }

  function verifyAll() {
    keepDraft();
    for (var position = 0; position < viewer.slides.length; position += 1) {
      var slide = viewer.slides[position], step = viewer.steps[slide.step], photos = photosOf(step);
      if (ready(step).length && photos.slice(slide.page * PAGE, (slide.page + 1) * PAGE).some(function (photo, offset) { return !step.viewed[slide.page * PAGE + offset]; })) {
        show(position);
        say("Look at the photos of each household first; this is the next one.");
        return;
      }
    }
    var items = [];
    viewer.steps.forEach(function (one) {
      ready(one).forEach(function (item) { if (!item.findings.length || one.seen) { items.push(item); } });
    });
    if (items.length) { askToVerify(items); } else { say("What is left has a remark. Look at each one."); }
  }

  function act(what) {
    if (viewer.busy) { return; }
    if (what === "confirm") {
      var boxes = byId("vf-panel-foot").querySelectorAll("[data-pick]");
      var chosen = (viewer.pending || []).filter(function (one, position) { return !boxes.length || (boxes[position] && boxes[position].checked); });
      if (!chosen.length) { say("Switch on at least one paper, or Cancel."); return; }
      viewer.pending = null;
      viewer.mode = "view";
      if (chosen.length) { verifyItems(chosen); }
      return;
    }
    if (what === "verify") { verifyStep(); return; }
    if (what === "all") { verifyAll(); return; }
    keepDraft();
    var item = target(), comment = viewer.draft.trim(), request;
    var decision = { action: what, fingerprint: item.fingerprint, step_order: item.step_order, comment: comment };
    if (what === "note") {
      if (!comment) { say("Write the note first."); return; }
      request = api("POST", path("note", item.id), { text: comment });
    } else if (what === "reject") {
      decision.points = Array.prototype.map.call(byId("vf-panel-foot").querySelectorAll("[data-point]:checked"), function (box) { return box.getAttribute("data-point"); });
      if (!decision.points.length && comment.length < 10) { say("Switch on a problem, or type it for the field team (ten characters or more)."); return; }
      request = api("POST", path("decide", item.id), decision);
    } else if (comment.length < 10) {
      say("Write it in ten characters or more.");
      byId("vf-comment").focus();
      return;
    } else if (what === "reopen") {
      request = api("POST", path("reopen", item.id), { reason: comment });
    } else if (what === "exception") {
      decision.category = byId("vf-category").value;
      if (!decision.category) { say("Choose why this is an exception."); return; }
      sure([item], function (days) { decision.days = days; finish(what, api("POST", path("decide", item.id), decision)); });
      return;
    } else { return; }
    finish(what, request);
  }

  function finish(what, request) {
    working(true);
    request.then(function (data) {
      working(false);
      replaceItem(data.item);
      tellAvni([data.item]);
      if (what === "reject" && data.item.kind === "challan") { holdHouses(data.item); }
      if (what === "note" || what === "reopen") { cancelMode(); drawPanel(); drawStrip(); } else { advance(); }
    }, function (error) {
      working(false);
      if (error.data && error.data.item) { replaceItem(error.data.item); viewer.mode = "view"; drawPanel(); drawStrip(); }
      say(failure(error));
    });
  }

  byId("vf-panel-foot").addEventListener("click", function (event) {
    var button = event.target.closest("[data-do]");
    if (!button) { return; }
    var what = button.getAttribute("data-do");
    if (what === "menu") { byId("vf-menu").classList.toggle("is-open"); }
    else if (what === "back") { cancelMode(); }
    else if (what === "next") { go(1); }
    else if (/-mode$/.test(what)) { setMode(what.replace("-mode", "")); }
    else { act(what); }
  });
  byId("vf-panel-foot").addEventListener("change", function (event) {
    if (event.target.id === "vf-target") { setMode(viewer.mode, event.target.value); }
    if (event.target.hasAttribute("data-pick")) { countPicked(); }
  });
  byId("vf-panel-body").addEventListener("click", function (event) {
    var wrong = event.target.closest("[data-wrong]");
    if (wrong) { setMode("reject", wrong.getAttribute("data-wrong")); }
  });
  byId("vf-strip").addEventListener("click", function (event) {
    var button = event.target.closest(".vf-strip-step");
    if (button) { show(slideOf(Number(button.getAttribute("data-step")))); }
  });
  byId("vf-prev").addEventListener("click", function () { go(-1); });
  byId("vf-next").addEventListener("click", function () { go(1); });
  byId("vf-close").addEventListener("click", closeViewer);
  byId("vf-photos").addEventListener("click", function (event) {
    if (event.target.closest("[data-reload]")) { drawStage(); return; }
    var shot = event.target.closest("[data-shot]");
    if (!shot || event.target.tagName !== "IMG") { return; }
    var index = Number(shot.getAttribute("data-shot"));
    if (viewer.focused !== index) { viewer.focused = index; viewer.zoom = 1; viewer.turn = 0; }
    if (viewer.zoom > 1) { zoom("reset"); } else { viewer.zoom = 2; fit(); }
  });
  viewer.node.querySelector(".vf-tools").addEventListener("click", function (event) {
    var button = event.target.closest("[data-zoom]");
    if (button) { zoom(button.getAttribute("data-zoom")); }
  });
  window.addEventListener("resize", function () { if (viewer.open) { fit(); } });

  document.addEventListener("keydown", function (event) {
    if (!viewer.open || (window.Swal && Swal.isVisible())) { return; }
    var key = event.key.length === 1 ? event.key.toLowerCase() : event.key, menu = byId("vf-menu");
    if (key === "Escape") {
      event.preventDefault();
      if (menu && menu.classList.contains("is-open")) { menu.classList.remove("is-open"); }
      else if (viewer.mode !== "view") { cancelMode(); } else { closeViewer(); }
      return;
    }
    if (typing(event) && event.target.type !== "checkbox") {
      if (key === "Enter" && (event.ctrlKey || event.metaKey) && viewer.mode !== "view") { event.preventDefault(); act(viewer.mode); }
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) { return; }
    if (viewer.mode === "confirm" && key === "Enter") { event.preventDefault(); act("confirm"); return; }
    var viewing = viewer.mode === "view", own = mine(current()).length > 0;
    var keys = {
      ArrowRight: function () { go(1); }, ArrowLeft: function () { go(-1); },
      "+": function () { zoom("in"); }, "=": function () { zoom("in"); }, "-": function () { zoom("out"); },
      "0": function () { zoom("reset"); }, t: function () { zoom("turn"); },
      v: function () { if (viewing) { act("verify"); } }, a: function () { if (viewing && viewer.steps.length > 1) { act("all"); } },
      r: function () { if (viewing && own) { setMode("reject"); } }, n: function () { if (viewing) { setMode("note"); } },
      l: function () { var tick = byId("vf-seen"); if (tick) { tick.checked = !tick.checked; keepDraft(); } }
    };
    if (keys[key]) { event.preventDefault(); keys[key](); }
  });

  // A short message at the bottom of the page for pages without a panel of their own.
  function notice(text) {
    var box = byId("vf-notice");
    if (!box) {
      box = document.createElement("div");
      box.id = "vf-notice";
      box.className = "vf-notice";
      box.setAttribute("role", "alert");
      document.body.appendChild(box);
    }
    box.textContent = text;
    box.classList.add("is-open");
    clearTimeout(box.timer);
    box.timer = setTimeout(function () { box.classList.remove("is-open"); }, 8000);
  }

  // ---------- small dialog: accept something missing as an exception ----------

  var dialog = { node: byId("vf-dialog"), gap: null };

  document.body.appendChild(dialog.node);

  function openDialog(gap, title) {
    dialog.gap = gap;
    byId("vf-dialog-title").textContent = "Accept as an exception";
    byId("vf-dialog-text").textContent = title + ". Use this only when it cannot be corrected. It is kept in the history with your name.";
    byId("vf-dialog-category").value = "";
    byId("vf-dialog-reason").value = "";
    byId("vf-dialog-msg").textContent = "";
    dialog.node.classList.add("is-open");
    byId("vf-dialog-category").focus();
  }

  byId("vf-dialog-cancel").addEventListener("click", function () { dialog.node.classList.remove("is-open"); });
  byId("vf-dialog-save").addEventListener("click", function () {
    var category = byId("vf-dialog-category").value, reason = byId("vf-dialog-reason").value.trim();
    if (!category) { byId("vf-dialog-msg").textContent = "Choose why this is an exception."; return; }
    if (reason.length < 10) { byId("vf-dialog-msg").textContent = "Write the reason, in ten characters or more."; return; }
    var save = byId("vf-dialog-save");
    save.disabled = true;
    byId("vf-dialog-msg").textContent = "Saving";
    api("POST", path("gap", dialog.gap), { category: category, reason: reason }).then(function () {
      window.location.reload();
    }, function (error) { save.disabled = false; byId("vf-dialog-msg").textContent = failure(error); });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && dialog.node.classList.contains("is-open")) { dialog.node.classList.remove("is-open"); }
  });

  // ---------- linking a monitoring visit to a household (household page) ----------

  var linking = { node: byId("vf-link-dialog"), slum: null, household: null, visits: [] };
  if (linking.node) { document.body.appendChild(linking.node); document.body.appendChild(byId("vf-reason-dialog")); }

  function openLink(button) {
    linking.slum = button.getAttribute("data-slum");
    linking.household = button.getAttribute("data-household");
    byId("vf-link-msg").textContent = "";
    byId("vf-link-comment").value = "";
    Array.prototype.forEach.call(linking.node.querySelectorAll("[data-link-phase]"), function (box) { box.checked = false; });
    byId("vf-visit-list").innerHTML = skeleton("row", 3);
    linking.node.classList.add("is-open");
    api("GET", path("visits", linking.slum) + "?house=" + encodeURIComponent(button.getAttribute("data-house"))).then(function (data) {
      byId("vf-visit-list").innerHTML = data.visits.length ? data.visits.map(function (visit) {
        return '<label class="vf-visit' + (visit.this_house ? " is-own" : "") + '"><input type="radio" name="vf-visit" value="' + esc(visit.uuid) + '">' +
          "<span><b>House " + esc(visit.house || "?") + "</b> · " + esc(visit.day) + " · ticked: " +
          esc(visit.phases.map(function (phase) { return PHASES[phase]; }).join(", ") || "none") + " · " + visit.photos + " photo" + (visit.photos === 1 ? "" : "s") + "</span></label>";
      }).join("") : '<p class="vf-empty">No toilet monitoring visit in this slum yet.</p>';
    }, function (error) { byId("vf-visit-list").innerHTML = problem(error); });
  }

  if (linking.node) {
    linking.node.addEventListener("click", function (event) {
      if (event.target.closest("[data-link-cancel]")) { linking.node.classList.remove("is-open"); }
    });
    byId("vf-link-save").addEventListener("click", function () {
      var chosen = linking.node.querySelector("input[name=vf-visit]:checked"), say = byId("vf-link-msg");
      var phases = Array.prototype.filter.call(linking.node.querySelectorAll("[data-link-phase]"), function (box) { return box.checked; })
        .map(function (box) { return box.value; });
      var comment = byId("vf-link-comment").value.trim();
      if (!chosen) { say.textContent = "Pick the visit."; return; }
      if (!phases.length) { say.textContent = "Tick the phases it covered."; return; }
      if (comment.length < 10) { say.textContent = "Write why it counts, in ten characters or more."; return; }
      var save = byId("vf-link-save");
      save.disabled = true;
      say.textContent = "Saving";
      api("POST", path("link", linking.slum), { household: linking.household, visit: chosen.value, phases: phases, comment: comment })
        .then(function () { window.location.reload(); }, function (error) { save.disabled = false; say.textContent = failure(error); });
    });
    var unlinking = null;
    byId("vf-reason-dialog").addEventListener("click", function (event) {
      if (event.target.closest("[data-reason-cancel]")) { byId("vf-reason-dialog").classList.remove("is-open"); }
    });
    byId("vf-reason-save").addEventListener("click", function () {
      var reason = byId("vf-reason-text").value.trim(), say = byId("vf-reason-msg");
      if (reason.length < 10) { say.textContent = "Write why, in ten characters or more."; return; }
      say.textContent = "Saving";
      api("POST", path("unlink", unlinking), { reason: reason }).then(function () { window.location.reload(); },
        function (error) { say.textContent = failure(error); });
    });
    document.addEventListener("click", function (event) {
      var link = event.target.closest("[data-vf-link]"), remove = event.target.closest("[data-vf-unlink]");
      if (link) { openLink(link); }
      if (remove) {
        unlinking = remove.getAttribute("data-vf-unlink");
        byId("vf-reason-text").value = "";
        byId("vf-reason-msg").textContent = "";
        byId("vf-reason-dialog").classList.add("is-open");
        byId("vf-reason-text").focus();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") { linking.node.classList.remove("is-open"); byId("vf-reason-dialog").classList.remove("is-open"); }
    });
  }

  // ---------- buttons on the household file, the slum register and the task lists ----------

  document.addEventListener("click", function (event) {
    var review = event.target.closest("[data-vf-review]"), gap = event.target.closest("[data-vf-gap]");
    if (gap) { openDialog(gap.getAttribute("data-vf-gap"), gap.getAttribute("data-vf-gap-title") || ""); return; }
    if (!review || byId("vf-bench")) { return; }
    event.preventDefault();
    event.stopPropagation();
    var changed = false, label = review.innerHTML, embedded = Boolean(document.querySelector(".vf-record"));
    var after = function () { if (embedded) { fillRecords(true); } else { window.location.reload(); } };
    if (review.getAttribute("aria-busy")) { return; }
    review.setAttribute("aria-busy", "true");
    if (review.tagName === "BUTTON" && !review.querySelector("img")) { review.innerHTML = '<i class="vf-spin vf-spin--dark"></i>Opening'; }
    var settle = function () { review.removeAttribute("aria-busy"); if (!review.querySelector("img")) { review.innerHTML = label; } };
    api("GET", path("item", review.getAttribute("data-vf-review"))).then(function (bundle) {
      settle();
      openViewer(stepsOf(bundle), 0, {
        changed: function () { changed = true; },
        done: after,
        closed: function () { if (changed) { after(); } }
      });
    }, function (error) { settle(); notice(failure(error)); });
  });

  // ---------- the same checks inside other pages (the Sanitation desk's challans) ----------
  // An element <span class="vf-record" data-vf-record="AVNI id"> is filled with the paper's photo tiles, its state
  // and a Check button that opens the review window above. Elements added later (the desk redraws its lists) are
  // filled too; people without verification access see nothing.

  // A long list loads the first FIRST_PHOTOS photos as they come into view; the later rows' tiles say "Show photos",
  // and one click loads that row's and the next MORE_ROWS - 1 rows' photos, so AVNI is never asked for all at once.
  // Ids are asked for CHUNK at a time; a failed answer offers "Try again" instead of asking again by itself.
  var records = { known: {}, opened: {}, asking: false, again: false, timer: null, off: false }, FIRST_PHOTOS = 40, MORE_ROWS = 30, CHUNK = 100;

  function recordHtml(paper, held) {
    if (!paper) { return '<span class="vf-record-none">Not checked here (before the start day)</span>'; }
    var waiting = paper.can.decide, words = paper.status === "waiting" && paper.level ? "Waiting for " + paper.level.name : STATE_NAMES[paper.status] || paper.status_name;
    var tiles = paper.photos.slice(0, 2).map(function (photo) { return thumb(paper, photo, 0, "vf-photo--tile" + (held ? " is-held" : "")); }).join("");
    if (held) { tiles = tiles.replace(/>Loading photo</g, ">Show photos<"); }
    return (tiles ? '<span class="vf-record-tiles" data-vf-review="' + paper.id + '" title="Open the photos">' + tiles + "</span>" : '<span class="vf-record-none">No photo</span>') +
      state(paper.exception && paper.status === "verified" ? "exception" : paper.status, words) +
      '<button type="button" class="ph-btn ph-btn--sm' + (waiting ? " ph-btn--primary" : "") + '" data-vf-review="' + paper.id + '">' + (waiting ? "Check" : "Open") + "</button>";
  }

  function fillRecords(again) {
    if (records.off) { return; }
    if (records.asking) { if (again) { records.again = true; } return; }
    var nodes = Array.prototype.slice.call(document.querySelectorAll(again ? ".vf-record" : ".vf-record:not([data-vf-filled])"));
    if (!nodes.length) { return; }
    if (again) {
      records.known = {};
      nodes.forEach(function (node) { node.removeAttribute("data-vf-filled"); });
    }
    var wanted = nodes.map(function (node) { return node.getAttribute("data-vf-record"); })
      .filter(function (uuid, index, all) { return uuid && all.indexOf(uuid) === index && !(uuid in records.known); });
    var draw = function () {
      // Photos already showing elsewhere on the page use up the first FIRST_PHOTOS; the rows drawn now do not.
      var left = FIRST_PHOTOS - Array.prototype.filter.call(document.querySelectorAll(".vf-record .vf-photo:not(.is-held)"), function (tile) {
        return nodes.indexOf(tile.closest(".vf-record")) === -1;
      }).length;
      nodes.forEach(function (node) {
        var uuid = node.getAttribute("data-vf-record"), paper = records.known[uuid];
        if (!(uuid in records.known)) { return; }
        var count = paper ? Math.min(paper.photos.length, 2) : 0;
        var held = count > 0 && left < count && !node.classList.contains("vf-record--big") && !records.opened[uuid];
        if (!held) { left -= count; }
        node.setAttribute("data-vf-filled", "1");
        node.innerHTML = recordHtml(paper, held);
      });
      watchThumbs(document);
    };
    if (!wanted.length) { draw(); return; }
    var asked = wanted.slice(0, CHUNK);
    nodes.forEach(function (node) { if (!node.getAttribute("data-vf-filled") && !node.firstChild) { node.innerHTML = '<i class="vf-skel vf-skel--w44"></i>'; } });
    records.asking = true;
    api("GET", URLS.records + "?uuids=" + encodeURIComponent(asked.join(","))).then(function (data) {
      records.asking = false;
      asked.forEach(function (uuid) { records.known[uuid] = data.records[uuid] || null; });
      draw();
      if (records.again) { records.again = false; fillRecords(true); } else { fillRecords(false); }
    }, function (error) {
      records.asking = false;
      if (error.status === 401 || error.status === 403) {
        records.off = true;
        document.body.classList.add("vf-records-off");
        return;
      }
      nodes.forEach(function (node) {
        if (node.getAttribute("data-vf-filled")) { return; }
        node.setAttribute("data-vf-filled", "failed");
        node.innerHTML = '<span class="vf-record-none">' + esc(failure(error)) + ' <button type="button" class="vf-link" data-vf-records-retry>Try again</button></span>';
      });
    });
  }

  document.addEventListener("click", function (event) {
    if (!event.target.closest("[data-vf-records-retry]")) { return; }
    Array.prototype.forEach.call(document.querySelectorAll('.vf-record[data-vf-filled="failed"]'), function (node) {
      node.removeAttribute("data-vf-filled");
      node.innerHTML = "";
    });
    fillRecords(false);
  });

  if (document.querySelector(".vf-record") || !byId("vf-bench")) {
    fillRecords(false);
    if ("MutationObserver" in window) {
      new MutationObserver(function () {
        clearTimeout(records.timer);
        records.timer = setTimeout(function () { if (document.querySelector(".vf-record:not([data-vf-filled])")) { fillRecords(false); } }, 150);
      }).observe(document.body, { childList: true, subtree: true });
    }
  }

  // ---------- the check screen ----------

  var bench = byId("vf-bench");
  if (!bench) { watchThumbs(document); return; }

  var params = new URLSearchParams(window.location.search);
  var view = {
    tab: params.get("tab") || "challan", city: params.get("city") || "", slum: params.get("slum") || "", phase: params.get("phase") || "",
    status: params.get("status") || bench.getAttribute("data-default-status") || "todo", q: params.get("q") || "", page: Number(params.get("page")) || 1,
    item: params.get("item") || "", rows: [], bundle: null, steps: []
  };
  // The date filter (partials/day_range.html) is drawn by the server from the address; its values are read from it.
  var dates = { cycle: bench.querySelector("[name=cycle]"), from: bench.querySelector("[name=from]"), to: bench.querySelector("[name=to]") };

  function readDates() {
    var custom = dates.cycle.value === "custom";
    view.cycle = dates.cycle.value;
    ["from", "to"].forEach(function (name) {
      dates[name].parentNode.hidden = !custom;
      view[name] = custom ? dates[name].value : "";
    });
  }
  readDates();

  function address() {
    var query = new URLSearchParams();
    ["tab", "city", "slum", "phase", "status", "q", "cycle", "from", "to", "item"].forEach(function (key) { if (view[key]) { query.set(key, view[key]); } });
    if (view.page > 1) { query.set("page", view.page); }
    window.history.replaceState(null, "", "?" + query.toString());
  }

  var asked = { queue: 0, item: 0 };

  function loadQueue(keep) {
    var ticket = ++asked.queue;
    if (!view.rows.length) { byId("vf-list").innerHTML = skeleton("row", 5); }
    byId("vf-list").setAttribute("aria-busy", "true");
    var query = new URLSearchParams();
    ["tab", "city", "slum", "phase", "status", "q", "cycle", "from", "to", "page"].forEach(function (key) { if (view[key]) { query.set(key, view[key]); } });
    var file = new URLSearchParams(query);
    file.delete("page");
    file.set("format", "xlsx");
    byId("vf-file").href = URLS.queue + "?" + file.toString();
    return api("GET", URLS.queue + "?" + query.toString()).then(function (data) {
      if (ticket !== asked.queue) { return; }
      byId("vf-list").removeAttribute("aria-busy");
      view.rows = data.rows;
      Object.keys(data.tabs).forEach(function (name) {
        var count = bench.querySelector('[data-count="' + name + '"]');
        if (count) { count.textContent = data.tabs[name] ? "(" + data.tabs[name] + ")" : ""; }
      });
      drawList(data);
      if (!keep || !view.item) {
        if (data.rows.length) { choose(data.rows[0].id); } else { clearDoc(); }
      }
    }, function (error) {
      if (ticket !== asked.queue) { return; }
      byId("vf-list").removeAttribute("aria-busy");
      byId("vf-list").innerHTML = problem(error, "queue");
      if (!view.bundle) { byId("vf-sheet").innerHTML = ""; }
    });
  }

  function drawList(data) {
    var list = byId("vf-list");
    if (!data.rows.length) {
      list.innerHTML = '<p class="vf-empty">' + (view.status === "todo" ? "Nothing is waiting for you here." : "Nothing matches.") + "</p>";
    } else {
      list.innerHTML = data.rows.map(function (row) {
        var what = row.todo && row.recheck ? state("sent_again", "Re-check") : row.todo ? state("waiting", "To check") : row.done ? state("verified") :
          row.rejected ? state("rejected") : state(row.status, row.waiting_for ? "With " + row.waiting_for : "");
        var sub = [row.phase_name, row.day, row.houses ? row.houses + (row.houses === 1 ? " house" : " houses") : ""].filter(Boolean).join(" · ");
        return '<button type="button" class="vf-row' + (String(row.id) === String(view.item) ? " is-active" : "") + '" role="option" data-id="' + row.id + '">' +
          '<div class="vf-row-top"><span>' + esc(row.label) + "</span>" + what + "</div>" +
          '<div class="vf-row-sub"><span>' + esc(row.slum) + "</span></div>" +
          '<div class="vf-row-sub"><span>' + esc(sub) + "</span>" + (row.overdue ? '<span class="vf-word vf-word--late">overdue</span>' : "") + "</div></button>";
      }).join("");
    }
    byId("vf-pager").innerHTML = "<span>" + data.total + (data.total === 1 ? " item" : " items") + "</span><span>" +
      (data.page > 1 ? '<button type="button" class="vf-link" data-page="' + (data.page - 1) + '">Previous</button> ' : "") +
      (data.page < data.pages ? '<button type="button" class="vf-link" data-page="' + (data.page + 1) + '">Next</button>' : "") + "</span>";
  }

  function clearDoc() {
    view.item = "";
    view.bundle = null;
    byId("vf-sheet").innerHTML = '<p class="vf-empty">' + (view.status === "todo" ? "All done. Nothing is waiting for you here." : "Nothing matches.") + "</p>";
    address();
  }

  function choose(id, then) {
    view.item = String(id);
    address();
    Array.prototype.forEach.call(byId("vf-list").querySelectorAll(".vf-row"), function (row) {
      row.classList.toggle("is-active", row.getAttribute("data-id") === view.item);
    });
    var ticket = ++asked.item;
    byId("vf-sheet").innerHTML = skeleton("sheet");
    return api("GET", path("item", id)).then(function (bundle) {
      if (ticket !== asked.item) { return; }
      view.bundle = bundle;
      view.steps = stepsOf(bundle);
      drawSheet();
      if (then) { then(); }
    }, function (error) {
      if (ticket !== asked.item) { return; }
      view.bundle = null;
      byId("vf-sheet").innerHTML = problem(error, "item");
    });
  }

  function firstToDo() {
    var found = 0;
    view.steps.some(function (step, position) { if (mine(step).length) { found = position; return true; } return false; });
    return found;
  }

  // A house on the challan, with its agreement's photos; a click opens the agreement's step in the review.
  function card(house) {
    var agreement = house.agreement, stepIndex = 0, notes = [];
    view.steps.forEach(function (step, position) { if (step.house === house.uuid && step.items[0].kind === "agreement") { stepIndex = position; } });
    var photos = agreement ? agreement.photos.slice(0, 2) : [];
    [house.line, agreement].forEach(function (part) { if (part) { part.findings.forEach(function (finding) { notes.push(finding.text); }); } });
    return '<div class="vf-card" data-step="' + stepIndex + '"><div class="vf-card-no">House ' + esc(house.number || "?") + '</div><div class="vf-card-name">' +
      esc(house.head || "Head not recorded") + "</div>" +
      (photos.length ? '<div class="vf-card-photos">' + photos.map(function (photo) { return thumb(agreement, photo, stepIndex); }).join("") + "</div>" : "") +
      (house.line ? '<div class="vf-card-line"><span>On this challan</span>' + shortState(house.line) + "</div>" : "") +
      '<div class="vf-card-line"><span>Agreement</span>' + shortState(agreement) + "</div>" +
      monitoringLine(house) +
      notes.map(function (text) { return '<p class="vf-remark">' + esc(text) + "</p>"; }).join("") + "</div>";
  }

  // The household's monitoring of this challan's phase, as worked out on the server.
  function monitoringLine(house) {
    var phase = view.steps[0].items[0].phase, entry = (house.lines || []).filter(function (row) { return row.key === "m_" + phase; })[0];
    if (!entry) { return ""; }
    return '<div class="vf-card-line"><span>Monitoring</span>' + state(entry.state, { ok: "Visited", waiting: "Visit to check",
      missing: "No visit yet", exception: "Exception", rejected: "Visit sent back" }[entry.state]) + "</div>";
  }

  function shortState(item) {
    if (item && item.held) { return state("waiting", "Waits for the challan"); }
    if (item && item.status === "waiting" && item.level && item.level.position > 1) { return state("waiting", "Waiting for " + item.level.name); }
    return item ? state(item.exception && item.status === "verified" ? "exception" : item.status) : state("none");
  }

  function drawSheet() {
    var bundle = view.bundle, item = view.steps[0].items[0], isChallan = item.kind === "challan";
    var todo = view.steps.some(function (step) { return mine(step).length; });
    var title = isChallan ? item.label : "House " + (item.house || "?") + (item.facts.head ? ", " + item.facts.head : "");
    var sub = [isChallan ? item.phase_name : item.kind_name, day(item.facts.day), item.slum, item.uploaded_by ? "by " + item.uploaded_by : ""].filter(Boolean).join(" · ");
    var html = '<div class="vf-sheet-head"><div><h2>' + esc(title) + "</h2><p>" + esc(sub) + " &nbsp; " + itemState(item) + "</p>" + (houseCount(item) ? '<p class="vf-count">' + houseCount(item) + houseWhere(item) + "</p>" : "") + "</div>" +
      '<button type="button" class="ph-btn vf-go' + (todo ? " ph-btn--primary" : "") + '" id="vf-open">' + (todo ? "Check" + (isChallan ? " this challan" : "") : "Open the photos") +
      '<span class="vf-key">Enter</span></button></div>';
    html += recheckHtml(item);
    if (item.can.blocked) { html += '<p class="vf-remark">' + esc(item.can.blocked) + "</p>"; }
    item.findings.forEach(function (finding) { html += '<p class="vf-remark">' + esc(finding.text) + "</p>"; });
    html += notesHtml(view.steps.reduce(function (all, step) { return all.concat(step.items); }, []));
    if (isChallan) {
      html += '<div class="vf-sheet-body"><div>' + (item.photos.length ? item.photos.map(function (photo, position) { return thumb(item, photo, 0, position ? "vf-photo--thumb" : "vf-photo--main"); }).join("") :
        '<div class="vf-nophoto">No photo</div>') + '</div><div class="vf-cards">' + bundle.houses.map(card).join("") + "</div></div>";
    } else {
      html += '<div class="vf-cards vf-cards--two">' + (item.photos.length ? item.photos.map(function (photo) { return thumb(item, photo, 0, "vf-photo--main"); }).join("") :
        '<div class="vf-nophoto">No photo</div>') + "</div>";
    }
    html += '<details class="vf-more-info"><summary>Details and history</summary>' + factsHtml(item, true) +
      (item.house ? '<p><a class="vf-link" href="' + esc(path("household", item.slum_id, item.house)) + '">Open the household file</a></p>' : "") +
      '<p><a class="vf-link" href="' + esc(path("slum", item.slum_id)) + '">Every household of this slum</a></p>' + historyHtml(item.history) + "</details>";
    byId("vf-sheet").innerHTML = html;
    watchThumbs(byId("vf-sheet"));
  }

  function review(step) {
    if (!view.bundle) { return; }
    openViewer(view.steps, step === undefined ? firstToDo() : step, {
      done: function () {
        var position = -1;
        view.rows.forEach(function (row, index) { if (String(row.id) === view.item) { position = index; } });
        var next = view.rows[position + 1];
        view.item = next ? String(next.id) : "";
        loadQueue(true).then(function () {
          var still = view.rows.some(function (row) { return String(row.id) === view.item; });
          if (still) { choose(view.item); } else if (view.rows.length) { choose(view.rows[0].id); } else { clearDoc(); }
        });
      },
      closed: function () { loadQueue(true); if (view.item) { choose(view.item); } }
    });
  }

  function move(by) {
    var position = -1;
    view.rows.forEach(function (row, index) { if (String(row.id) === view.item) { position = index; } });
    var next = view.rows[Math.max(0, Math.min(view.rows.length - 1, position + by))];
    if (next && String(next.id) !== view.item) {
      choose(next.id);
      var row = byId("vf-list").querySelector('[data-id="' + next.id + '"]');
      if (row && row.scrollIntoView) { row.scrollIntoView({ block: "nearest" }); }
    }
  }

  /* Agreements and factsheets are not given per phase, so the phase cannot be chosen there. */
  function phaseSelect() {
    var off = view.tab === "agreement" || view.tab === "factsheet";
    byId("vf-phase").disabled = off;
    byId("vf-phase").title = off ? "Only challans and monitoring visits have a phase" : "";
  }

  function filtered() { view.page = 1; view.item = ""; address(); loadQueue(false); }

  Array.prototype.forEach.call(bench.querySelectorAll("[data-tab]"), function (tab) {
    tab.classList.toggle("is-active", tab.getAttribute("data-tab") === view.tab);
    tab.addEventListener("click", function () {
      view.tab = tab.getAttribute("data-tab");
      Array.prototype.forEach.call(bench.querySelectorAll("[data-tab]"), function (other) { other.classList.toggle("is-active", other === tab); });
      phaseSelect();
      filtered();
    });
  });
  byId("vf-city").value = view.city;
  byId("vf-phase").value = view.phase;
  if (byId("vf-phase").selectedIndex < 0) { view.phase = ""; byId("vf-phase").value = ""; }
  phaseSelect();
  byId("vf-phase").addEventListener("change", function () { view.phase = this.value; filtered(); });
  byId("vf-status").value = view.status;
  byId("vf-q").value = view.q;
  byId("vf-city").addEventListener("change", function () { view.city = this.value; view.slum = ""; filtered(); });
  byId("vf-status").addEventListener("change", function () { view.status = this.value; filtered(); });
  Object.keys(dates).forEach(function (name) {
    dates[name].addEventListener("change", function () {
      var before = view.cycle + view.from + view.to;
      readDates();
      if (view.cycle === "custom" && name === "cycle" && !view.from && !view.to) { dates.from.focus(); }
      if (view.cycle + view.from + view.to !== before) { filtered(); }
    });
  });
  var searchTimer = null;
  byId("vf-q").addEventListener("input", function () {
    var box = this;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { view.q = box.value; filtered(); }, 300);
  });
  byId("vf-list").addEventListener("click", function (event) {
    var row = event.target.closest("[data-id]");
    if (row) { choose(row.getAttribute("data-id")); }
  });
  byId("vf-pager").addEventListener("click", function (event) {
    var button = event.target.closest("[data-page]");
    if (button) { view.page = Number(button.getAttribute("data-page")); view.item = ""; loadQueue(false); }
  });
  bench.addEventListener("click", function (event) {
    var retry = event.target.closest("[data-retry]");
    if (!retry) { return; }
    if (retry.getAttribute("data-retry") === "queue") { loadQueue(Boolean(view.item)); } else { choose(view.item); }
  });
  byId("vf-sheet").addEventListener("click", function (event) {
    var photo = event.target.closest(".vf-photo"), house = event.target.closest(".vf-card");
    if (event.target.closest("#vf-open")) { review(); }
    else if (photo && photo.classList.contains("is-failed")) { loadThumb(photo); }
    else if (photo) { review(Number(photo.getAttribute("data-step"))); }
    else if (house) { review(Number(house.getAttribute("data-step"))); }
  });
  document.addEventListener("keydown", function (event) {
    if (viewer.open || dialog.node.classList.contains("is-open") || event.ctrlKey || event.metaKey || event.altKey) { return; }
    if (typing(event)) {
      if (event.key === "Escape") { event.target.blur(); }
      return;
    }
    var key = event.key;
    if (key === "j" || key === "J" || key === "ArrowDown") { event.preventDefault(); move(1); }
    else if (key === "k" || key === "K" || key === "ArrowUp") { event.preventDefault(); move(-1); }
    else if (key === "Enter" || key === "o" || key === "O") { if (!event.target.closest("button, a")) { event.preventDefault(); review(); } }
    else if (key === "/") { event.preventDefault(); byId("vf-q").focus(); }
  });

  var wanted = view.item, openNow = params.get("open") === "1";
  loadQueue(Boolean(wanted)).then(function () {
    if (wanted) { choose(wanted, openNow ? function () { review(); } : null); }
  });
})();

/* A select marked data-vf-autosubmit shows its choice at once (the Missing page's city). */
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("select[data-vf-autosubmit]"), function (select) {
    if (select.form) { select.addEventListener("change", function () { select.form.submit(); }); }
  });
}());

/* Missing page: "Tick all on this page", and a confirmation before a bulk decision. */
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("input[data-vf-check-all]"), function (all) {
    all.addEventListener("change", function () {
      Array.prototype.forEach.call(all.form.querySelectorAll("input[name='" + all.getAttribute("data-vf-check-all") + "']"), function (box) {
        box.checked = all.checked;
      });
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-vf-confirm]"), function (button) {
    button.addEventListener("click", function (event) {
      if (!window.confirm(button.getAttribute("data-vf-confirm"))) { event.preventDefault(); }
    });
  });
}());
