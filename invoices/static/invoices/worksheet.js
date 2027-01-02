/* The bill page: the vendor's bill on the left, its challans on the right. Figures come from the server. */
(function () {
  "use strict";

  var DATA = JSON.parse(document.getElementById("inv-data").textContent);
  var TOKEN = document.getElementById("inv-data").getAttribute("data-token");
  var URLS = DATA.urls;
  var QUIET = 5000, PREVIEW_WAIT = 350, TIMEOUT = 45000;
  var MESSAGES = {
    0: "The server could not be reached. Check the internet connection and try again.",
    401: "You have been signed out. Reload the page and sign in again; nothing was saved.",
    403: "You are not allowed to do this.",
    404: "This is no longer there. Reload the page.",
    500: "Something went wrong on the server. Nothing was saved. Try again; if it happens again, tell the developer.",
    timeout: "The server is taking too long. Try again."
  };
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  var state = { id: null, version: 0, status: "draft", groups: [], reasons: {}, picks: {}, dirty: false, saving: false,
                ready: null, preview: null, asked: [], seq: { ready: 0, preview: 0, dialog: 0, toilet: 0 },
                edits: 0, queued: false, dateTouched: false, practice: false, canReal: false,
                quantities: {}, pending: {}, editing: false, leftOut: {}, moved: [], open: {}, chipsShut: { other: true } };
  var previewTimer = null, saveTimer = null;

  function byId(id) { return document.getElementById(id); }

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "text") { node.textContent = attrs[key]; }
      else if (key === "className") { node.className = attrs[key]; }
      else if (attrs[key] !== null && attrs[key] !== undefined && attrs[key] !== false) { node.setAttribute(key, attrs[key]); }
    });
    (children || []).forEach(function (child) {
      if (child) { node.appendChild(typeof child === "string" ? document.createTextNode(child) : child); }
    });
    return node;
  }

  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } }

  function path(name, id) { return URLS[name].replace(/\/0(\.json|\/)/, "/" + encodeURIComponent(id) + "$1"); }

  function api(method, url, body) {
    var options = { method: method, credentials: "same-origin",
      headers: { "X-Requested-With": "XMLHttpRequest", "X-CSRFToken": TOKEN, "Accept": "application/json" } };
    if (body !== undefined) { options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(body); }
    var timer, stop = window.AbortController ? new AbortController() : null;
    if (stop) { options.signal = stop.signal; timer = setTimeout(function () { stop.abort(); }, TIMEOUT); }
    return fetch(url, options).then(function (response) {
      clearTimeout(timer);
      var json = /json/.test(response.headers.get("Content-Type") || "");
      if (response.redirected || (!json && response.status < 400)) { throw { status: 401, message: MESSAGES[401] }; }
      return (json ? response.json() : Promise.resolve({})).catch(function () { return {}; }).then(function (data) {
        if (!response.ok) {
          throw { status: response.status, data: data,
                  message: (data && data.error) || MESSAGES[response.status >= 500 ? 500 : response.status] || MESSAGES[500] };
        }
        return data;
      });
    }, function (error) {
      clearTimeout(timer);
      throw { status: 0, message: error && error.name === "AbortError" ? MESSAGES.timeout : MESSAGES[0] };
    });
  }

  function say(text, bad) {
    var node = byId("inv-message");
    node.textContent = text || "";
    node.title = text || "";
    node.className = "ws-message" + (bad ? " is-bad" : "");
  }

  // ---------- numbers and dates as the accountant reads them ----------

  function grouped(whole) {
    var head = whole.slice(0, -3), tail = whole.slice(-3), parts = [];
    while (head.length > 2) { parts.unshift(head.slice(-2)); head = head.slice(0, -2); }
    if (head) { parts.unshift(head); }
    return parts.concat([tail]).join(",");
  }

  function rupees(text, places) {
    if (text === null || text === undefined || text === "") { return "—"; }
    var value = String(text), sign = value.charAt(0) === "-" ? "-" : "";
    var bits = value.replace("-", "").split(".");
    var decimals = (bits[1] || "").replace(/0+$/, "");
    var keep = Math.max(2, Math.min(places || 2, decimals.length));
    return sign + "₹" + grouped(bits[0]) + "." + (decimals + "0000").slice(0, keep);
  }

  function count(text) {
    var bits = String(text).split(".");
    return grouped(bits[0]) + (bits[1] ? "." + bits[1] : "");
  }

  function plainDay(day) {
    return ("0" + day.getDate()).slice(-2) + "-" + ("0" + (day.getMonth() + 1)).slice(-2) + "-" + day.getFullYear();
  }

  function isoDay(text) {
    var match = /^\s*(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4})\s*$/.exec(text || "");
    if (!match || Number(match[3]) < 2000 || Number(match[3]) > 2100) { return ""; }
    var day = new Date(Number(match[3]), Number(match[2]) - 1, Number(match[1]));
    if (day.getDate() !== Number(match[1]) || day.getMonth() !== Number(match[2]) - 1) { return ""; }
    return match[3] + "-" + ("0" + match[2]).slice(-2) + "-" + ("0" + match[1]).slice(-2);
  }

  function fromIso(text) {
    var bits = String(text || "").split("-");
    return bits.length === 3 ? bits[2] + "-" + bits[1] + "-" + bits[0] : "";
  }

  function shownDay(iso) {
    var bits = String(iso || "").split("-");
    return bits.length === 3 ? bits[2] + "-" + MONTHS[Number(bits[1]) - 1] + "-" + bits[0] : "";
  }

  function locked() { return state.status === "paid" || state.status === "cancelled"; }

  // ---------- what the server needs: the paper's fields and the choices ----------

  function form(finish) {
    return {
      id: state.id, version: state.version, vendor: DATA.vendor, city: DATA.city, bill_number: byId("inv-number").value,
      bill_date: isoDay(byId("inv-date").value) || byId("inv-date").value, bill_total: byId("inv-total").value,
      transport: byId("inv-transport").value, loading: byId("inv-loading").value, groups: state.groups,
      reasons: state.reasons, sponsor_projects: state.picks, finish: !!finish, quantities: quantitiesToSend(), moved: state.moved
    };
  }

  // ---------- kit quantities changed on the bill ----------

  var WAITING_REASON = "Reason not chosen yet";

  function quantitiesToSend() {
    var all = {};
    Object.keys(state.quantities).forEach(function (key) { all[key] = state.quantities[key]; });
    Object.keys(state.pending).forEach(function (key) { all[key] = { quantity: state.pending[key].quantity, reason: WAITING_REASON }; });
    return all;
  }

  function pendingKeys() { return Object.keys(state.pending); }

  function setPending(key, value, kit, label) {
    var typed = String(value).trim();
    var stored = state.quantities[key];
    if (typed === "" || (kit !== null && Number(typed) === Number(kit) && !stored)) { delete state.pending[key]; }
    else if (stored && Number(typed) === Number(stored.quantity)) { delete state.pending[key]; }
    else { state.pending[key] = { quantity: typed, kit: kit, label: label }; }
  }

  function askQuantityReason(then) {
    var body = byId("inv-modal-body");
    clear(body);
    var keys = pendingKeys();
    var bad = keys.filter(function (key) { var n = Number(state.pending[key].quantity); return !(n >= 0) || !/^\d+(\.\d{1,3})?$/.test(state.pending[key].quantity); });
    if (bad.length) {
      say("Type a quantity of 0 or more, with at most 3 decimals: " + bad.map(function (key) { return state.pending[key].label; }).join(", "), true);
      return;
    }
    body.appendChild(el("p", { text: "These quantities change on this bill only:" }));
    body.appendChild(el("ul", { className: "ws-changes" }, keys.map(function (key) {
      var item = state.pending[key];
      return el("li", { text: item.label + ": " + (item.kit === null ? "no kit" : "kit " + item.kit) + " → " + item.quantity +
        (Number(item.quantity) === 0 ? " (left out of this bill)" : "") });
    })));
    var pick = el("select", { className: "inv-select", id: "inv-qty-reason" }, [el("option", { value: "", text: "Choose the reason" })]
      .concat((DATA.quantity_reasons || []).map(function (text) { return el("option", { value: text, text: text }); }))
      .concat([el("option", { value: "other", text: "Other (type it)" })]));
    var other = el("textarea", { className: "inv-input ws-reason-text", rows: "2", maxlength: "200", placeholder: "Why the quantity differs",
      hidden: true });
    pick.addEventListener("change", function () {
      var old = body.querySelector(".inv-modal-error");
      if (old) { body.removeChild(old); }
      other.hidden = pick.value !== "other";
      if (!other.hidden) { other.focus(); }
    });
    body.appendChild(el("label", {}, ["Reason", pick]));
    body.appendChild(other);
    openModal("Why did these quantities change?", "Use these quantities", function () {
      var reason = pick.value === "other" ? other.value.trim() : pick.value;
      if (!pick.value) { return Promise.reject({ message: "Choose the reason." }); }
      if (pick.value === "other" && reason.length < 5) { return Promise.reject({ message: "Type the reason (5 characters or more)." }); }
      keys.forEach(function (key) {
        var item = state.pending[key];
        if (item.kit !== null && Number(item.quantity) === Number(item.kit)) { delete state.quantities[key]; }
        else { state.quantities[key] = { quantity: String(Number(item.quantity)), reason: reason }; }
      });
      state.pending = {};
      state.editing = false;
      changed();
      if (then) { setTimeout(then, 0); }
      return Promise.resolve();
    });
    pick.focus();
  }

  function toggleEditing() {
    if (locked()) { return; }
    if (state.editing && pendingKeys().length) { askQuantityReason(); return; }
    state.editing = !state.editing;
    if (state.preview) { drawBill(state.preview); }
    if (state.editing) {
      var first = document.querySelector("#ws-editor .ws-cell-input");
      if (first) { first.focus(); }
    }
  }

  function cancelEditing() {
    state.pending = {};
    state.editing = false;
    changed();
    if (state.preview) { drawBill(state.preview); }
  }

  function touched() {
    state.dirty = true;
    state.edits += 1;
  }

  function dateProblem() {
    var text = byId("inv-date").value.trim();
    if (!text || isoDay(text)) { return ""; }
    var match = /^(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4})$/.exec(text);
    if (!match) { return "Write the bill date as DD-MM-YYYY, for example 05-12-2026."; }
    if (Number(match[3]) < 2000 || Number(match[3]) > 2100) { return "The year " + match[3] + " cannot be right."; }
    return match[1] + "-" + match[2] + "-" + match[3] + " is not a day of the calendar.";
  }

  function changed(event) {
    if (locked()) { return; }
    if (event && event.target) {
      var holder = event.target.closest(".ws-field");
      if (holder) {
        holder.classList.remove("is-problem");
        Array.prototype.forEach.call(holder.querySelectorAll(".ws-error"), function (node) { holder.removeChild(node); });
      }
    }
    touched();
    byId("inv-saved").textContent = state.status === "entered" ? "Changes not saved yet" : "Not saved yet";
    clearTimeout(previewTimer);
    if (!dateProblem()) { previewTimer = setTimeout(preview, PREVIEW_WAIT); }
    clearTimeout(saveTimer);
    if (state.status === "draft" && DATA.mode !== 0) { saveTimer = setTimeout(autosave, QUIET); }
    drawTodo();
  }

  // ---------- the vendor's challans ----------

  function groupKey(group) {
    return group.challan ? "challan:" + group.challan.uuid : "toilet:" + group.slum.id + ":" + group.phase;
  }

  function ticked(group) {
    return state.groups.some(function (item) { return item.challan && group.challan && item.challan === group.challan.uuid; });
  }

  function loadReady(after) {
    var seq = ++state.seq.ready;
    var url = URLS.ready + "?city=" + encodeURIComponent(DATA.city) + "&vendor=" + encodeURIComponent(DATA.vendor) +
      (state.id ? "&id=" + encodeURIComponent(state.id) : "");
    return api("GET", url).then(function (data) {
      if (seq !== state.seq.ready) { return; }
      state.ready = data.groups;
      drawChips();
      preview();
      if (after) { after(); }
    }, function (error) {
      if (seq !== state.seq.ready) { return; }
      clear(byId("inv-chips"));
      byId("inv-chips").appendChild(el("span", { className: "inv-message is-bad", text: error.message }));
    });
  }

  function dropButton(item) {
    var drop = el("button", { type: "button", className: "ws-btn ws-btn--small", text: "Take off", disabled: locked() });
    drop.addEventListener("click", function () {
      state.groups = state.groups.filter(function (other) { return other !== item; });
      drawChips();
      changed();
    });
    return drop;
  }

  function missingCount(line) {
    return line.houses.filter(function (house) { return house.quantity === null; }).length;
  }

  function houseList(houses) {
    var list = houses.map(function (house) { return String(house.number); }).sort(function (a, b) {
      return (parseInt(a, 10) || 1e9) - (parseInt(b, 10) || 1e9) || (a < b ? -1 : a > b ? 1 : 0);
    });
    return list.length > 12 ? list.slice(0, 12).join(", ") + " and " + (list.length - 12) + " more" : list.join(", ");
  }

  function dateField(name) { return document.querySelector("#inv-days [name='" + name + "']"); }

  function inDates(group) {
    var cycle = dateField("cycle").value;
    var range = cycle === "custom" ? [dateField("from").value, dateField("to").value] : DATA.ranges[cycle] || ["", ""];
    if (range[0] && range[1] && range[0] > range[1]) { range = [range[1], range[0]]; }
    if (!range[0] && !range[1]) { return true; }
    var day = group.challan ? group.challan.date : "";
    return !!day && (!range[0] || day >= range[0]) && (!range[1] || day <= range[1]);
  }

  function drawDates() {
    var custom = dateField("cycle").value === "custom";
    ["from", "to"].forEach(function (name) { dateField(name).parentNode.hidden = !custom; });
    if (state.ready !== null) { drawChips(); }
  }

  function drawChips() {
    var box = byId("inv-chips");
    clear(box);
    if (state.ready === null) { box.appendChild(skeleton("inv-skeleton--line")); return; }
    var onBill = state.ready.filter(function (group) { return group.state === "ready" && ticked(group); });
    var ready = state.ready.filter(function (group) { return group.state === "ready" && !ticked(group) && inDates(group); });
    var waiting = state.ready.filter(function (group) { return group.state !== "ready" && inDates(group); });
    var hidden = state.ready.filter(function (group) { return !ticked(group) && !inDates(group); }).length;
    byId("inv-days-note").hidden = !hidden;
    byId("inv-days-note").textContent = hidden + " challan" + (hidden === 1 ? "" : "s") + " of other dates not shown.";
    function sponsorsOf(group) { return (group.sponsors || []).filter(function (item) { return item.name; }); }
    function groupOf(item) {
      return state.ready.filter(function (group) { return group.challan && group.challan.uuid === item.challan; })[0];
    }
    function sponsorOfItem(item) {
      var group = item.challan ? groupOf(item) : null;
      if (!group) { return ""; }
      var list = sponsorsOf(group);
      if (item.houses) {
        var hit = list.filter(function (entry) { return entry.uuids.some(function (uuid) { return item.houses.indexOf(uuid) >= 0; }); })[0];
        return hit ? hit.name : "";
      }
      return list.length === 1 ? list[0].name : "";
    }
    var billSponsor = "";
    state.groups.some(function (item) { billSponsor = sponsorOfItem(item); return !!billSponsor; });
    state.billSponsor = billSponsor;
    byId("inv-sponsor").hidden = !billSponsor;
    byId("inv-sponsor").textContent = billSponsor ? "Sponsor: " + billSponsor : "";
    function sponsorLine(name) { return name ? el("span", { className: "ws-sponsor-line", text: "Sponsor: " + name }) : null; }
    function someHouses(numbersList) {
      return el("span", { className: "ws-houses-list", text: "House" + (numbersList.length === 1 ? " " : "s ") + numbersList.join(", ") +
        " (only this sponsor's)" });
    }
    var addable = [], others = [];
    ready.forEach(function (group) {
      var list = sponsorsOf(group);
      if (DATA.one_sponsor || list.length <= 1) {
        var name = list.length ? list[0].name : "";
        (billSponsor && name !== billSponsor ? others : addable).push({ group: group, name: name, houses: null });
        return;
      }
      list.forEach(function (entry) {
        (billSponsor && entry.name !== billSponsor ? others : addable).push({ group: group, name: entry.name, houses: entry.uuids,
          numbers: entry.houses });
      });
    });
    onBill.forEach(function (group) {
      var item = state.groups.filter(function (entry) { return entry.challan === group.challan.uuid; })[0];
      if (!item || !item.houses) { return; }
      sponsorsOf(group).forEach(function (entry) {
        if (!entry.uuids.some(function (uuid) { return item.houses.indexOf(uuid) >= 0; })) {
          others.push({ group: group, name: entry.name, houses: entry.uuids, numbers: entry.houses });
        }
      });
    });
    function meta(group) {
      return group.challan.day + ", " + group.phase_name + ", " + group.slum.name + ", " + group.houses_to_bill + " house" +
        (group.houses_to_bill === 1 ? "" : "s");
    }
    function numbers(group) {
      var list = group.house_numbers || [];
      var out = (group.left_out || []).map(function (item) {
        return el("span", { className: "ws-notgiven", title: "AVNI has no count (or 0) for this item, so these houses are billed the other items only",
          text: "Not given, left out of " + item.material + ": house" + (item.houses.length === 1 ? " " : "s ") + item.houses.join(", ") + " (" + item.why + ")" });
      });
      (ticked(group) ? [] : group.questions || []).forEach(function (text) {
        out.push(el("span", { className: "ws-notgiven", text: text + " Add the challan to answer it on the bill." }));
      });
      if (!list.length && !out.length) { return null; }
      return el("span", {}, [list.length ? el("span", { className: "ws-houses-list", text: "House" + (list.length === 1 ? " " : "s ") + list.join(", ") }) : null].concat(out));
    }
    function section(title, note, cls) {
      var key = (cls || "ready").replace("ws-group--", "");
      var open = state.chipsShut[key] !== true;
      var arrow = el("span", { className: "ws-group-arrow", "aria-hidden": "true", text: open ? "▾" : "▸" });
      var head = el("button", { type: "button", className: "ws-group-head", "aria-expanded": String(open) }, [arrow, el("h4", {}, [title])]);
      var body = el("div", { className: "ws-group-body", hidden: !open }, [note ? el("p", { className: "ws-group-note", text: note }) : null]);
      head.addEventListener("click", function () {
        var now = body.hidden;
        body.hidden = !now;
        state.chipsShut[key] = !now;
        arrow.textContent = now ? "▾" : "▸";
        head.setAttribute("aria-expanded", String(now));
      });
      box.appendChild(el("section", { className: "ws-group " + (cls || "") }, [head, body]));
      return body;
    }
    var mine = section("On this bill (" + (onBill.length + state.groups.filter(function (item) {
      return !item.challan || !state.ready.some(function (group) { return group.challan && group.challan.uuid === item.challan; });
    }).length) + ")", billSponsor && !locked() ? "This bill is for " + billSponsor + ": only " + billSponsor + "'s challans can be added." : null,
      "ws-group--bill");
    onBill.forEach(function (group) {
      var item = state.groups.filter(function (entry) { return entry.challan === group.challan.uuid; })[0];
      var picked = item && item.houses && !locked() ? sponsorsOf(group).filter(function (entry) {
        return entry.uuids.some(function (uuid) { return item.houses.indexOf(uuid) >= 0; }); })[0] : null;
      var remove = el("button", { type: "button", className: "ws-link", text: "Remove", disabled: locked() });
      remove.addEventListener("click", function () {
        state.groups = state.groups.filter(function (item) { return item.challan !== group.challan.uuid; });
        drawChips();
        changed();
      });
      mine.appendChild(el("div", { className: "ws-challan is-on" }, [el("div", {}, [el("strong", { text: "Challan " + group.challan.number }),
        el("span", { text: meta(group) }), picked ? someHouses(picked.houses) : numbers(group),
        sponsorLine(picked ? picked.name : sponsorOfItem(item || { challan: group.challan.uuid }))]), locked() ? null : remove]));
    });
    state.groups.forEach(function (item) {
      var known = item.challan ? state.ready.filter(function (group) { return group.challan && group.challan.uuid === item.challan; })[0] : null;
      if (known && known.state === "ready") { return; }
      var slum = item.challan ? null : (DATA.slums[String(DATA.city)] || []).filter(function (pair) { return String(pair[0]) === String(item.slum); })[0];
      mine.appendChild(el("div", { className: "ws-challan is-on" }, [el("div", {}, [
        el("strong", { text: known ? "Challan " + known.challan.number + " is waiting again" : (item.challan ? "Challan no longer open" : "Toilet data") }),
        el("span", { text: known ? (known.waiting[0] || "See Check before adding") + ". Take it off, or wait until it is ready." :
          item.challan ? "No longer waiting to be billed for this vendor" :
          (slum ? slum[1] : "slum") + ", " + item.phase + ", " + item.houses.length + " houses" })]), dropButton(item)]));
    });
    if (!mine.querySelector(".ws-challan")) { mine.appendChild(el("p", { className: "ws-muted", text: "Nothing yet. Add the challans written on this bill from Ready to add below." })); }
    if (addable.length) {
      var readyBox = section("Ready to add (" + addable.length + ")", billSponsor ? "Checked, sponsor " + billSponsor +
        ". Add the ones written on this bill." : "Checked. Add the ones written on this bill; the first one sets the bill's sponsor.",
        "ws-group--ready");
      addable.forEach(function (entry) {
        var group = entry.group;
        var add = el("button", { type: "button", className: "ws-btn ws-btn--small ws-btn--primary", text: "Add", disabled: locked(),
          "aria-label": "Add challan " + group.challan.number + (entry.name ? ", sponsor " + entry.name : "") });
        add.addEventListener("click", function () {
          state.groups.push(entry.houses ? { challan: group.challan.uuid, houses: entry.houses.slice() } : { challan: group.challan.uuid });
          drawChips();
          changed();
        });
        readyBox.appendChild(el("div", { className: "ws-challan" }, [el("div", {}, [el("strong", { text: "Challan " + group.challan.number }),
          el("span", { text: meta(group) }), entry.houses ? someHouses(entry.numbers) : numbers(group), sponsorLine(entry.name)]), add]));
      });
    }
    if (others.length) {
      var otherBox = section("Other sponsors, not for this bill (" + others.length + ")", "This bill is for " + billSponsor +
        ". One bill holds one sponsor's houses: enter these on another bill.", "ws-group--other");
      others.forEach(function (entry) {
        otherBox.appendChild(el("div", { className: "ws-challan ws-challan--other" }, [el("div", {}, [
          el("strong", { text: "Challan " + entry.group.challan.number }), el("span", { text: meta(entry.group) }),
          entry.houses ? someHouses(entry.numbers) : numbers(entry.group), sponsorLine(entry.name)])]));
      });
    }
    if (waiting.length) {
      var waitBox = section("Check before adding (" + waiting.length + ")", "These cannot be added yet. Every check must be done first: the challan, the agreement and the monitoring.", "ws-group--wait");
      waiting.forEach(function (group) {
        var actions = el("div", { className: "ws-challan-actions" });
        if (group.needs_rates) {
          actions.appendChild(el("a", { className: "ws-btn ws-btn--small", href: URLS.rates, text: "Add rates" }));
        }
        if (group.can_check && !locked()) {
          var check = el("button", { type: "button", className: "ws-btn ws-btn--small", text: "Check now" });
          check.addEventListener("click", function () { checkNow({ id: group.paper }, group); });
          actions.appendChild(check);
        }
        var toAsk = group.asks.filter(function (row) { return !row.asked_on; }), ask = null;
        if (toAsk.length && !locked()) {
          ask = el("button", { type: "button", className: "ws-link ws-ask", text: "Ask data team to " + askWords(toAsk) });
          ask.addEventListener("click", function () { askChecks(toAsk, group); });
        } else if (group.paper && group.papers.length && !locked()) {
          var note = el("button", { type: "button", className: "ws-link", text: "Add a note" });
          note.addEventListener("click", function () { addNote(group); });
          actions.appendChild(note);
        }
        var why = el("ul", { className: "ws-why" }, (group.blocks || []).map(function (block) {
          return el("li", { className: "ws-why-" + block.team }, [el("span", { text: block.text }), el("small", { text: block.who })]);
        }));
        var all = group.waiting.length ? el("details", { className: "ws-why-all" }, [
          el("summary", { text: "All reasons (" + group.waiting.length + ")" }),
          el("ul", {}, group.waiting.map(function (text) { return el("li", { text: text }); }))]) : null;
        waitBox.appendChild(el("div", { className: "ws-challan ws-challan--wait" }, [
          el("div", {}, [el("strong", { text: "Challan " + group.challan.number }), el("span", { text: meta(group) }), numbers(group),
            sponsorLine(sponsorsOf(group).map(function (entry) { return entry.name; }).join(", ")),
            el("p", { className: "ws-why-head", text: group.waits_at || "Cannot be added yet" }), why,
            group.check_why ? el("p", { className: "ws-asked", text: group.check_why + "." }) : null,
            ask].concat(group.asks.filter(function (row) { return row.asked_on; }).map(function (row) {
              return el("p", { className: "ws-asked", text: "Asked on " + row.asked_on + " by " + row.asked_by + " to " + askLine(row) });
            }), [all])), actions]));
      });
    }
    if (!state.ready.length && !state.groups.length) {
      box.appendChild(el("p", { className: "ws-muted", text: "Nothing of " + DATA.vendor_name +
        " is waiting to be billed. For material given before challans were compulsory, open the section below." }));
    }
    Array.prototype.forEach.call(box.querySelectorAll(".ws-group-body"), function (body) {
      Array.prototype.forEach.call(body.querySelectorAll(".ws-challan > div:first-child > strong"), function (title, index) {
        title.insertBefore(el("span", { className: "ws-order", text: (index + 1) + ". " }), title.firstChild);
      });
    });
  }

  function fillSlums() {
    var select = byId("inv-slum");
    (DATA.slums[String(DATA.city)] || []).forEach(function (slum) { select.appendChild(el("option", { value: slum[0], text: slum[1] })); });
  }

  function loadToilet() {
    var slum = byId("inv-slum").value, phase = byId("inv-phase").value, box = byId("inv-toilet-houses");
    if (!slum) { box.textContent = "Pick a slum."; return; }
    box.textContent = "Loading…";
    var seq = ++state.seq.toilet;
    api("GET", URLS.toilet + "?city=" + encodeURIComponent(DATA.city) + "&vendor=" + encodeURIComponent(DATA.vendor) +
        "&slum=" + encodeURIComponent(slum) + "&phase=" + encodeURIComponent(phase)).then(function (data) {
      if (seq !== state.seq.toilet) { return; }
      clear(box);
      if (!data.group.houses.length) {
        box.appendChild(el("p", { className: "inv-empty", text: "No house of this vendor got this phase before challans were compulsory." }));
        return;
      }
      var existing = state.groups.filter(function (item) { return String(item.slum) === slum && item.phase === phase; })[0];
      var picked = existing ? existing.houses.slice() : [];
      data.group.houses.forEach(function (house) {
        var tick = el("input", { type: "checkbox", disabled: locked() });
        tick.checked = picked.indexOf(house.uuid) >= 0;
        tick.addEventListener("change", function () {
          picked = picked.filter(function (uuid) { return uuid !== house.uuid; });
          if (tick.checked) { picked.push(house.uuid); }
          state.groups = state.groups.filter(function (item) { return !(String(item.slum) === slum && item.phase === phase); });
          if (picked.length) { state.groups.push({ slum: Number(slum), phase: phase, houses: picked.slice() }); }
          drawChips();
          changed();
        });
        box.appendChild(el("label", { className: "inv-chip" }, [tick, "House " + house.number + " · given " + house.given]));
      });
    }, function (error) { if (seq === state.seq.toilet) { box.textContent = error.message; } });
  }

  // ---------- the bill: lines, sponsors, totals, remarks ----------

  function preview() {
    var seq = ++state.seq.preview;
    if (!state.groups.length && !locked()) { state.preview = null; drawBill(null); return; }
    api("POST", URLS.preview, form(false)).then(function (data) {
      if (seq !== state.seq.preview) { return; }
      state.preview = data;
      state.asked = data.asked || [];
      if (!state.dirty) { state.drift = data.drift || ""; }     // while typing, what was found before it stays
      state.moved = (data.moved || []).map(function (change) { return change.key; });     // shown now, so the bill may be saved with it
      var redraw = false;
      (data.moved || []).forEach(function (change) {
        state.groups.forEach(function (item) {
          if (item.challan === change.challan && item.houses && change.houses && item.houses.join() !== change.houses.join()) {
            item.houses = change.houses.slice();
            redraw = true;
          }
        });
      });
      if (redraw) { drawChips(); }
      state.leftOut = {};
      (data.remarks || []).forEach(function (remark) {
        if (remark.code === "A26" && /left out/.test(remark.text) && remark.where && remark.where.house) {
          state.leftOut[remark.where.house + ":" + remark.where.material] = { house: remark.where.house, number: remark.where.number,
            material: remark.where.material, text: remark.text };
        }
      });
      drawBill(data);
    }, function (error) {
      if (seq !== state.seq.preview) { return; }
      say(error.message, true);
      if (error.data && error.data.remarks) { drawRemarks(error.data.remarks); }
    });
  }

  function lock(title) { return el("span", { className: "inv-lock", title: title, "aria-label": title, text: "🔒" }); }

  function houseButton(line, house) {
    var asked = state.asked.indexOf(house.uuid) >= 0;
    var text = house.number + " (" + (house.quantity === null ? "?" : house.quantity) + (house.qty_source === "typed" ? "*" : "") + ")";
    var source = house.qty_source === "avni" ? "AVNI count" + (house.case ? ", " + house.case : "") : (house.qty_source === "kit" ? (house.case || "case not set") + " kit" :
      (house.qty_source === "typed" ? "changed on this bill from " + (house.kit_quantity === null ? "no kit" : "kit " + house.kit_quantity) +
        ": " + house.change_reason : "no quantity"));
    if (house.extra) {
      text += " " + house.extra.short;
      source = house.extra.text + ", " + source;
    }
    var button = el("button", { type: "button", className: "inv-house" + (asked ? " is-asked" : ""), disabled: locked(),
      title: "House " + house.number + ": " + source + (house.shifted_from ? "; material shifted from " + house.shifted_from : "") +
        (asked ? "; change requested from the data team" : locked() ? "" : "; click if AVNI is wrong") }, [text + (asked ? " ⚑" : "")]);
    button.addEventListener("click", function () { askChange(line, house); });
    return button;
  }

  function units(text, scale) { return Math.round(parseFloat(text || "0") * scale); }

  function fromUnits(total, places) {
    var sign = total < 0 ? "-" : "", whole = Math.abs(total), scale = Math.pow(10, places);
    var tail = String(whole % scale);
    return sign + Math.floor(whole / scale) + "." + ("000" + tail).slice(-places);
  }

  function sameOr(values, words) {
    return values.every(function (value) { return value === values[0]; }) ? values[0] : words;
  }

  function drawMaterial(table, group) {
    var lines = group.lines;
    var open = !!state.open[group.material.id] || (state.editing && lines.some(function (line) { return line.editable; }));
    var houses = lines.reduce(function (sum, line) { return sum + line.houses.length; }, 0);
    var missing = lines.reduce(function (sum, line) { return sum + missingCount(line); }, 0);
    var quantity = lines.reduce(function (sum, line) { return sum + units(line.quantity, 1000); }, 0);
    var gst = lines.reduce(function (sum, line) { return sum + units(line.figures.gst, 100); }, 0);
    var amount = lines.reduce(function (sum, line) { return sum + units(line.figures.line_total, 100); }, 0);
    var rates = lines.map(function (line) { return line.rate; });
    var percents = lines.map(function (line) { return line.gst_percent; });
    var asked = lines.some(function (line) { return line.houses.some(function (house) { return state.asked.indexOf(house.uuid) >= 0; }); });
    var arrow = el("button", { type: "button", className: "ws-expand", "aria-expanded": String(open),
      "aria-label": (open ? "Hide" : "Show") + " the challans of " + group.material.name }, [open ? "▾" : "▸"]);
    var head = el("tbody", { className: "ws-mat" + (open ? " is-open" : "") }, [el("tr", {}, [
      el("td", {}, [el("div", { className: "ws-mat-name" }, [arrow, el("div", {}, [el("strong", { text: group.material.name }),
        el("small", { text: lines.length === 1 ? "1 challan" : "Total of " + lines.length + " challans" })])])]),
      el("td", {}, [houses + " house" + (houses === 1 ? "" : "s") + (asked ? " ⚑" : "")]),
      el("td", { className: "num" }, (missing ? [el("span", { className: "ws-noqty", text: "No quantity" }),
        el("small", { text: missing + " of " + houses + " house" + (houses === 1 ? "" : "s") })]
        : [count(fromUnits(quantity, 3).replace(/\.?0+$/, "")) + " " + group.material.unit].concat(lines.length > 1 ?
          [el("small", { className: "ws-sum", text: lines.length > 6 ? "total of " + lines.length + " challans" :
            "= " + lines.map(function (line) { return count(line.quantity); }).join(" + ") })] : [])).concat(state.editing && !locked() ?
        [el("small", { className: "ws-edit-tag", text: lines.some(function (line) { return line.editable; }) ?
          "Type below" : "From AVNI: change in AVNI" })] : [])),
      el("td", { className: "num" }, [sameOr(rates, null) === null ? "Varies" : rupees(rates[0], 4)]),
      el("td", { className: "num" }, [sameOr(percents, null) === null ? "Varies" : percents[0] + "%",
        el("small", { text: rupees(fromUnits(gst, 2)) })]),
      el("td", { className: "num" }, [el("strong", { text: rupees(fromUnits(amount, 2)) })])
    ])]);
    function show(now) {
      group.bodies.forEach(function (body) { body.hidden = !now; });
      head.classList.toggle("is-open", now);
      arrow.textContent = now ? "▾" : "▸";
      arrow.setAttribute("aria-expanded", String(now));
      arrow.setAttribute("aria-label", (now ? "Hide" : "Show") + " the challans of " + group.material.name);
    }
    head.addEventListener("click", function (event) {
      if (event.target.closest("a, input") || (event.target.closest("button") && event.target.closest("button") !== arrow)) { return; }
      var now = !head.classList.contains("is-open");
      state.open[group.material.id] = now;
      show(now);
    });
    table.appendChild(head);
    group.bodies.forEach(function (body) { table.appendChild(body); });
    show(open);
  }

  function editValue(key, fallback) {
    if (state.pending[key]) { return state.pending[key].quantity; }
    return fallback;
  }

  function drawEditor(data) {
    var lines = data.lines.filter(function (line) { return line.editable; });
    var materials = [], seenMaterial = {}, names = {};
    data.lines.forEach(function (line) { names[line.material.id] = line.material.name; });
    lines.forEach(function (line) {
      if (!seenMaterial[line.material.id]) { seenMaterial[line.material.id] = true; materials.push(line.material); }
    });
    Object.keys(state.leftOut).forEach(function (key) {
      var item = state.leftOut[key];
      if (!seenMaterial[item.material]) {
        seenMaterial[item.material] = true;
        materials.push({ id: item.material, name: names[item.material] || "Item " + item.material });
      }
    });
    var sections = [], bySection = {}, placed = {};
    function rowOf(sectionKey, title, uuid, number) {
      var section = bySection[sectionKey];
      if (!section) { section = bySection[sectionKey] = { title: title, rows: [], byHouse: {} }; sections.push(section); }
      if (!section.byHouse[uuid]) { section.byHouse[uuid] = { uuid: uuid, number: number, cells: {} }; section.rows.push(section.byHouse[uuid]); }
      placed[uuid] = sectionKey;
      return section.byHouse[uuid];
    }
    lines.forEach(function (line) {
      var title = line.challan_number ? "Challan " + line.challan_number : "Toilet data, " + line.phase_name;
      line.houses.forEach(function (house) {
        var kit = house.qty_source === "typed" ? house.kit_quantity : (house.qty_source === "kit" ? house.quantity : null);
        rowOf(line.group, title, house.key, house.number + (house.extra ? " (" + house.extra.text + ")" : "")).cells[line.material.id] = {
          value: house.quantity === null ? "" : house.quantity, kit: kit };
      });
    });
    Object.keys(state.leftOut).forEach(function (key) {
      var item = state.leftOut[key];
      var row = placed[item.house] ? bySection[placed[item.house]].byHouse[item.house] :
        rowOf("left-out", "Left out of this bill (type a quantity to bring a house back)", item.house, item.number);
      row.cells[item.material] = { value: "0", kit: null };
    });
    var totals = {};
    var head = el("tr", {}, [el("th", { text: "House" })].concat(materials.map(function (material) {
      return el("th", { className: "num", text: material.name });
    })));
    var table = el("table", { className: "ws-grid-table", id: "ws-editor-table" }, [el("thead", {}, [head])]);
    sections.forEach(function (section) {
      var body = el("tbody", {}, [el("tr", { className: "ws-grid-section" }, [el("th", { colspan: String(materials.length + 1),
        text: section.title + " · " + section.rows.length + " house" + (section.rows.length === 1 ? "" : "s") })])]);
      section.rows.forEach(function (row) {
        body.appendChild(el("tr", { className: "ws-grid-row" }, [el("th", { scope: "row", text: row.number })].concat(materials.map(function (material) {
          var cellData = row.cells[material.id];
          if (!cellData) { return el("td", { className: "ws-cell ws-cell--none", text: "—" }); }
          var key = row.uuid + ":" + material.id;
          var label = "House " + row.number + ", " + material.name;
          var input = el("input", { className: "ws-cell-input", inputmode: "decimal", value: editValue(key, cellData.value),
            "aria-label": label, "data-key": key, "data-material": String(material.id) });
          var cell = el("td", { className: "ws-cell" + (state.pending[key] || state.quantities[key] ? " is-changed" : "") }, [input,
            el("small", { text: cellData.kit === null ? (cellData.value === "0" ? "left out" : "no kit") : "kit " + count(cellData.kit) })]);
          input.addEventListener("focus", function () { input.select(); });
          input.addEventListener("input", function () {
            setPending(key, input.value, cellData.kit, label);
            cell.classList.toggle("is-changed", !!(state.pending[key] || state.quantities[key]));
            touched();
            editorTotals();
            changed();
          });
          input.addEventListener("keydown", function (event) {
            if (event.key !== "Enter") { return; }
            event.preventDefault();
            var all = Array.prototype.slice.call(byId("ws-editor").querySelectorAll(".ws-cell-input"));
            var next = all[all.indexOf(input) + 1];
            if (next) { next.focus(); } else { byId("inv-edit-qty").focus(); }
          });
          return cell;
        }))));
      });
      table.appendChild(body);
    });
    table.appendChild(el("tfoot", {}, [el("tr", {}, [el("th", { text: "Total" })].concat(materials.map(function (material) {
      totals[material.id] = el("td", { className: "num ws-grid-total" });
      return totals[material.id];
    })))]));
    var summary = el("p", { className: "ws-grid-summary", id: "ws-editor-summary" });
    var box = el("div", { className: "ws-editor", id: "ws-editor" }, [
      el("p", { className: "ws-edit-note", id: "ws-edit-note", text: "Type what each house got. The grey figure is the kit; 0 means not given. " +
        "Quantities from AVNI (bricks, cement, sand…) are not here: they cannot be changed on the bill, correct them in AVNI and the bill takes them after the sync." }),
      el("div", { className: "ws-grid-wrap" }, [table]), summary]);
    function editorTotals() {
      materials.forEach(function (material) {
        var sum = Array.prototype.slice.call(table.querySelectorAll(".ws-cell-input[data-material='" + material.id + "']"))
          .reduce(function (total, input) { var n = Number(input.value); return total + (isFinite(n) ? units(input.value, 1000) : 0); }, 0);
        totals[material.id].textContent = count(fromUnits(sum, 3).replace(/\.?0+$/, ""));
      });
      var changes = pendingKeys().length;
      summary.textContent = changes ? changes + " change" + (changes === 1 ? "" : "s") + " not saved yet. Save changes asks the reason." :
        (lines.length ? "No changes yet." : "No kit item on this bill.");
    }
    editorTotals();
    if (!materials.length) { box.appendChild(el("p", { className: "ws-muted", text: "Every item on this bill comes from AVNI: nothing to type here." })); }
    return box;
  }

  function drawBill(data) {
    var box = byId("inv-lines");
    if (data && state.editing && !locked()) {
      if (!byId("ws-editor")) { clear(box); box.appendChild(drawEditor(data)); }
      editButtons(data);
      drawFigures(data);
      return;
    }
    clear(box);
    if (!data) {
      box.appendChild(el("p", { className: "ws-empty", text: "Add a challan and its items appear here." }));
      ["inv-subtotal", "inv-gst-total", "inv-system", "inv-should", "inv-charges"].forEach(function (id) { byId(id).textContent = "₹0.00"; });
      byId("inv-round").textContent = "—";
      byId("ws-diff").className = "ws-diff";
      clear(byId("inv-hints"));
      drawRemarks([]);
      drawTodo();
      return;
    }
    var table = el("table", { className: "ws-table" }, [el("thead", {}, [el("tr", {}, [
      el("th", { text: "Item" }), el("th", { text: "Houses" }), el("th", { className: "num", text: "Qty" }),
      el("th", { className: "num", text: "Rate" }), el("th", { className: "num", text: "GST" }), el("th", { className: "num", text: "Amount" })
    ])])]);
    var groups = [], byMaterial = {};
    data.lines.forEach(function (line) {
      var body = el("tbody", { className: "ws-line", "data-material": line.material.name });
      if (!byMaterial[line.material.id]) {
        byMaterial[line.material.id] = { material: line.material, lines: [], bodies: [] };
        groups.push(byMaterial[line.material.id]);
      }
      byMaterial[line.material.id].lines.push(line);
      byMaterial[line.material.id].bodies.push(body);
      var editing = false;
      var detail = el("tr", { className: "ws-houses-row", hidden: true }, [el("td", { colspan: "6" }, [
        el("p", { className: "ws-muted", text: locked() ? "Quantity per house as it was saved with the bill." : line.editable ? "Quantity per house from the kit. To change one, use Edit quantities above." :
          "Quantity per house from AVNI. Click a house if AVNI is wrong: the data team corrects it." }),
        el("div", { className: "inv-houses" }, line.houses.map(function (house) { return houseButton(line, house); }))])]);
      var asked = line.houses.some(function (house) { return state.asked.indexOf(house.uuid) >= 0; });
      var changedHere = line.houses.some(function (house) { return house.qty_source === "typed"; });
      var toggle = el("button", { type: "button", className: "ws-link", "aria-expanded": String(editing) },
        [line.houses.length + " house" + (line.houses.length === 1 ? "" : "s") + (asked ? " ⚑" : "") + (changedHere ? " · changed" : "")]);
      toggle.addEventListener("click", function () {
        detail.hidden = !detail.hidden;
        toggle.setAttribute("aria-expanded", String(!detail.hidden));
      });
      body.appendChild(el("tr", {}, [
        el("td", { className: "ws-sub-item" }, [el("strong", { text: line.challan_number ? "Challan " + line.challan_number : "Toilet data" }),
          el("small", { text: line.phase_name + ", part of the " + line.material.name + " total" })]),
        el("td", {}, [toggle].concat(line.cases && line.cases.length ? line.cases.map(function (item) {
          return el("span", { className: "ws-houses-list", text: item[0].replace(" ", "\u00a0") + ":\u00a0" + houseList(item[1].map(function (number) {
            return { number: number }; })) });
        }) : [el("span", { className: "ws-houses-list", text: houseList(line.houses) })])),
        el("td", { className: "num" }, missingCount(line) ? [el("span", { className: "ws-noqty", text: "No quantity" }),
          el("small", { text: missingCount(line) + " of " + line.houses.length + " house" + (line.houses.length === 1 ? "" : "s") })]
          : [count(line.quantity) + " " + line.material.unit]),
        el("td", { className: "num", title: line.rate_source }, [rupees(line.rate, 4)]),
        el("td", { className: "num" }, [line.gst_percent + "%", el("small", { text: rupees(line.figures.gst) })]),
        el("td", { className: "num" }, [el("strong", { text: rupees(line.figures.line_total) })])
      ]));
      if (missingCount(line) && !locked()) {
        body.appendChild(el("tr", { className: "ws-noqty-row" }, [el("td", { colspan: "6" }, [
          el("span", { text: "No quantity for house" + (missingCount(line) === 1 ? " " : "s ") + houseList(line.houses.filter(function (house) {
            return house.quantity === null; })) + ". " + (line.editable ?
            "This item comes from the kit: add the kit for this house's case under Materials and kits, or type it with Edit quantities." :
            "AVNI has no count for this item and house: the data team fills it in the tracking form.") })])]));
      }
      body.appendChild(detail);
    });
    groups.forEach(function (group) { drawMaterial(table, group); });
    box.appendChild(el("div", { className: "ws-table-wrap" }, [table]));
    editButtons(data);
    var sponsors = drawSponsors(data.lines);
    box.appendChild(el("details", { className: "ws-fold ws-fold--inner" }, [el("summary", { text: "Sponsors of these houses" }), sponsors]));
    drawFigures(data);
  }

  function editButtons(data) {
    var editButton = byId("inv-edit-qty");
    editButton.hidden = locked() || !data.lines.some(function (line) { return line.editable; }) && !Object.keys(state.leftOut).length;
    editButton.textContent = state.editing ? "Save changes" : "Edit quantities";
    editButton.classList.toggle("ws-btn--primary", state.editing);
    byId("inv-edit-cancel").hidden = !state.editing || locked();
  }

  function drawFigures(data) {
    byId("inv-subtotal").textContent = data.rupees.subtotal;
    byId("inv-gst-total").textContent = data.rupees.gst_total;
    byId("inv-system").textContent = data.rupees.system_total;
    byId("inv-should").textContent = data.rupees.system_total;
    byId("inv-charges").textContent = rupees((Number(data.figures.transport || 0) + Number(data.figures.loading || 0)).toFixed(2));
    var off = data.figures.round_off;
    byId("inv-round").textContent = off === null ? "Type the total" : (Number(off) === 0 ? "Matches" : rupees(off));
    byId("ws-diff").className = "ws-diff" + (off === null ? "" : (Math.abs(Number(off)) <= 1 ? " is-ok" : " is-off"));
    byId("inv-transport-hint").textContent = data.transport_hint || "";
    byId("inv-drift").hidden = !state.drift;
    byId("inv-drift").textContent = state.drift || "";
    var hints = byId("inv-hints");
    clear(hints);
    data.hints.forEach(function (text) { hints.appendChild(el("p", { text: text })); });
    drawRemarks(data.remarks);
    drawTodo();
  }

  function drawSponsors(lines) {
    var houses = {};
    lines.forEach(function (line) { line.houses.forEach(function (house) { houses[house.uuid] = house; }); });
    var bySponsor = {}, picks = [], missing = [];
    Object.keys(houses).forEach(function (uuid) {
      var house = houses[uuid];
      if (house.sponsor_projects.length > 1) { picks.push(house); return; }
      var name = house.sponsor ? house.sponsor + (house.sponsor_projects.length ? " (" + house.sponsor_projects[0].name + ")" : "") :
        (house.avni_sponsor ? house.avni_sponsor + " (AVNI name not matched to a sponsor yet)" : "No sponsor in AVNI");
      (bySponsor[name] = bySponsor[name] || []).push(house.number);
      if (house.missing_papers && house.missing_papers.length) { missing.push(house.number + ": " + house.missing_papers.join(", ")); }
    });
    var box = el("div", { className: "inv-sponsors" });
    Object.keys(bySponsor).forEach(function (name) {
      box.appendChild(el("div", {}, [el("strong", { text: name }), ": house" + (bySponsor[name].length > 1 ? "s " : " ") + bySponsor[name].join(", ")]));
    });
    picks.forEach(function (house) {
      var select = el("select", { "aria-label": "Sponsor project of house " + house.number, disabled: locked() },
        [el("option", { value: "", text: "Pick the project" })].concat(house.sponsor_projects.map(function (project) {
          return el("option", { value: project.id, text: project.name });
        })));
      select.value = state.picks[house.uuid] ? String(state.picks[house.uuid]) : (house.sponsor_project ? String(house.sponsor_project) : "");
      select.addEventListener("change", function () {
        if (select.value) { state.picks[house.uuid] = Number(select.value); } else { delete state.picks[house.uuid]; }
        changed();
      });
      box.appendChild(el("div", {}, [el("strong", { text: house.sponsor }), " has several projects here: house " + house.number + " ", select]));
    });
    if (missing.length) {
      box.appendChild(el("details", { className: "inv-hint" }, [
        el("summary", { text: "Papers still to come for the sponsor (" + missing.length + " house" + (missing.length === 1 ? "" : "s") + "): not needed for this bill" }),
        el("ul", {}, missing.map(function (text) { return el("li", { text: text }); }))]));
    }
    return box;
  }

  function typingLeft(remark) {
    return !state.tried && ((remark.code === "A18") || (remark.code === "A20" && !byId("inv-number").value.trim()));
  }

  var PLAIN = {
    A1: ["Already on another bill", "These houses are left out of this bill."],
    A2: ["No challan in AVNI", "The city team uploads the challan; until then these houses cannot be billed."],
    A3: ["Challan not verified yet", "It can go on a bill only after every level has checked it. Take it off, or wait."],
    A4: ["House on the challan not verified yet", "It is checked together with its challan in Data verification."],
    A5: ["Agreement cancelled", "A house with a cancelled agreement is not billed."],
    A38: ["Agreement not verified yet", "Ask the data team to verify the agreement: the button is under the challan in the list."],
    A6: ["Toilet data does not match the challan", "The city team corrects the toilet form or the challan in AVNI."],
    A7: ["Material shifted to another house", "Billed to the house that got it."],
    A8: ["House not in the AVNI copy", "Left out of this bill."],
    A9: ["Toilet data used after challans became compulsory", "Use the challan instead."],
    A10: ["AVNI does not name this vendor", "Left out of this bill."],
    A11: ["AVNI name not matched yet", "The developer matches it in admin."],
    A12: ["No rate on the rate card", "Add the rate in Rate cards and kits."],
    A13: ["Change requests still open", "The bill can be entered; the data team answers the request."],
    A14: ["No quantity for an item", "Ask the data team for the count, or add the kit."],
    A16: ["GST on a vendor without GST", "Correct the rate card."],
    A17: ["Quantity or rate is zero", "Ask the data team to correct AVNI, or correct the rate card."],
    A18: ["Vendor bill total not typed", "Type the total written on the vendor's bill."],
    A19: ["Vendor bill total differs from the system total", "Check the vendor's bill, or write why."],
    A20: ["Bill number", "Type the bill number from the vendor's bill; the same number cannot be used twice for a vendor."],
    A21: ["Bill date", "Check the date on the vendor's bill."],
    A22: ["No sponsor in AVNI", "Every house needs its sponsor: the data team picks it in AVNI's tracking form."],
    A23: ["Sponsor has no project here", "Only a note: the bill can still be entered."],
    A24: ["Sponsor differs from the allocation", "Only a note: AVNI is followed."],
    A25: ["A money rule failed", "The developer has been told; do not enter this bill yet."],
    A32: ["AVNI count missing for a Type A-D house", "Bricks, cement and sand are always given to Type A-D: the data team fills the count in AVNI."],
    A33: ["No count in AVNI for any house", "The data team checks the counts in AVNI; if nothing was given, nothing is billed."],
    A31: ["Monitoring not done yet", "The data team checks the visit, links one, or accepts the house without one. Ask them: the button is under the challan in the list."],
    A30: ["Item not given to some houses", "Left out of that item only; their other items are billed. Check the vendor's bill if a house did get it."],
    A34: ["Completed without this material", "Only a note: the whole list is on the Invoices overview."],
    A35: ["Extra or shifted material", "Each delivery is paid once, to the vendor who brought it. Put the dates, the vendor or the older bill right."],
    A36: ["A challan changed in AVNI", "The bill shows the houses as they are now. It is only saved when you save it."],
    A37: ["One delivery or two", "Ask the city team if you do not know. The other houses of these challans are billed as always."],
    A26: ["Quantity changed on this bill", "Typed instead of the kit, with the reason."],
    A27: ["Also on an old-screen bill", "Fine on a trial bill: compare it with the old screen. It cannot be made real."]
  };

  function plainOf(code) { return PLAIN[String(code).split(":")[0]]; }     // A37 is followed by the two houses it asks about

  function choiceOf(remark) {
    var typed = state.reasons[remark.code] || "";
    return remark.where.choices.filter(function (choice) { return typed.indexOf(choice) === 0; })[0] || "";
  }

  function choiceBox(remark) {
    var select = el("select", { className: "inv-select", "aria-label": "Answer: " + remark.text, "data-reason": remark.code, disabled: locked() },
      [el("option", { value: "", text: "Not answered yet" })].concat(remark.where.choices.map(function (choice) {
        return el("option", { value: choice, text: choice });
      })));
    select.value = choiceOf(remark);
    select.addEventListener("change", function () {
      state.reasons[remark.code] = select.value;
      changed();
    });
    return select;
  }

  function houseNumber(remark) {
    if (remark.where && remark.where.number) { return String(remark.where.number); }
    if (remark.where && remark.where.houses) { return ""; }   // its text names all its houses
    var id = remark.where && remark.where.house;
    if (!id) { return ""; }
    var numbers = {};
    ((state.preview && state.preview.lines) || []).forEach(function (line) {
      line.houses.forEach(function (house) { numbers[house.uuid] = house.number; });
    });
    (state.ready || []).forEach(function (group) {
      (group.houses || []).forEach(function (house) { numbers[house.uuid] = house.number; });
    });
    if (numbers[id]) { return numbers[id]; }
    var written = /House ([^:,]+)[:,]/.exec(remark.text || "");
    return written ? written[1] : "";
  }

  function gathered(remarks) {
    var groups = [];
    remarks.forEach(function (remark) {
      var house = houseNumber(remark);
      var found = groups.filter(function (group) { return group.code === remark.code && group.kind === remark.kind && remark.kind !== "reason" &&
        remark.code !== "A35"; })[0];     // each of these says something else
      if (found && house) { found.houses.push(house); found.items.push(remark); return; }
      groups.push({ code: remark.code, kind: remark.kind, houses: house ? [house] : [], items: [remark], text: remark.text });
    });
    return groups.map(function (group) {
      var plain = plainOf(group.code);
      group.title = plain && group.houses.length > 1 ? plain[0] + ": houses " + group.houses.join(", ") : group.text;
      group.help = plain ? plain[1] : "";
      return group;
    });
  }

  function drawRemarks(remarks) {
    var box = byId("inv-remarks");
    clear(box);
    var HEADINGS = { stop: "Fix these first: they stop the bill", reason: "Needs a reason: write why before entering",
      question: "Answer this: is it one delivery or two?",
      hold: "For your information: the bill can still be entered", remark: "For your information: the bill can still be entered" };
    var lastHeading = "";
    gathered(remarks.filter(function (remark) { return !typingLeft(remark); })).forEach(function (group) {
      var heading = HEADINGS[group.kind] || HEADINGS.remark;
      if (heading !== lastHeading && !locked()) {
        box.appendChild(el("h4", { className: "ws-remarks-head ws-remarks-head--" + group.kind, text: heading }));
        lastHeading = heading;
      }
      var node = el("div", { className: "inv-remark is-" + group.kind }, [el("strong", { text: group.title }),
        group.help ? el("div", { className: "inv-remark-help", text: group.help }) : null]);
      if (group.items[0].where && group.items[0].where.choices) {
        node.appendChild(choiceBox(group.items[0]));
      } else if (group.kind === "reason") {
        var input = el("input", { className: "inv-input", placeholder: "Why? (at least 5 characters)", maxlength: "300",
                                  "aria-label": "Reason: " + group.title, "data-reason": group.code });
        input.value = state.reasons[group.code] || "";
        input.disabled = locked();
        input.addEventListener("input", function () {
          state.reasons[group.code] = input.value;
          touched();
          clearTimeout(saveTimer);
          if (state.status === "draft" && DATA.mode !== 0) { saveTimer = setTimeout(autosave, QUIET); }
          drawTodo();
        });
        node.appendChild(input);
      }
      box.appendChild(node);
    });
    if (locked() && !remarks.length) { box.appendChild(el("p", { className: "ws-muted", text: "No reason and no changed quantity." })); }
  }

  // ---------- the to-do line: what is left before the bill can be entered ----------

  function drawTodo() {
    var box = byId("inv-todo");
    clear(box);
    var remarks = state.preview ? state.preview.remarks : [];
    var stops = gathered(remarks.filter(function (remark) { return remark.kind === "stop" && !typingLeft(remark); })).length;
    var off = state.preview ? state.preview.figures.round_off : null;
    var steps = [
      [state.groups.length > 0, state.groups.length ? state.groups.length + " challan" + (state.groups.length === 1 ? "" : "s") + " on the bill" :
        "Add the challans written on the bill", state.groups.length ? "" : "Click Add on each ready challan written on this bill."],
      [!!byId("inv-number").value.trim(), "Bill number typed"],
      [!!isoDay(byId("inv-date").value), "Bill date", state.dateTouched || state.id ? "" : "Today: change it if the bill says another day."],
      [!!byId("inv-total").value.trim(), "Vendor bill total typed"],
      [off !== null && (Math.abs(Number(off)) <= 1 || (state.reasons.A19 || "").trim().length >= 5),
        off !== null && Math.abs(Number(off)) > 1 ? "Total differs: reason written" : "Total matches the system",
        off !== null && Math.abs(Number(off)) > 1 && (state.reasons.A19 || "").trim().length < 5 ? "Write why, or check the vendor's bill." : ""],
      [stops === 0, stops ? stops + " problem" + (stops === 1 ? "" : "s") + " to sort out" : "No problems"]
    ];
    remarks.forEach(function (remark) {
      if (remark.kind === "reason") {
        steps.push([(state.reasons[remark.code] || "").trim().length >= 5,
          "Reason for: " + ((plainOf(remark.code) || [remark.text])[0]).toLowerCase()]);
      }
    });
    steps.forEach(function (step) {
      box.appendChild(el("li", { className: step[0] ? "is-done" : "is-todo" }, [el("span", { className: "ws-tick", "aria-hidden": "true",
        text: step[0] ? "✓" : "" }), el("span", {}, [step[1], step[2] ? el("small", { text: step[2] }) : null])]));
    });
    if (locked()) { box.hidden = true; } else { box.hidden = false; }
  }

  function askChange(line, house) {
    if (!state.id) {
      say("Type the bill number and let the draft save first; the request is then tied to this bill.", true);
      byId("inv-number").focus();
      return;
    }
    var body = byId("inv-modal-body");
    clear(body);
    var what = el("select", { className: "inv-select" }, [["quantity", "Quantity wrong"], ["not_on_challan", "House not on this challan"],
      ["vendor", "Vendor wrong"], ["sponsor", "Sponsor wrong"], ["phase_date", "Phase or date wrong"], ["other", "Other"]].map(function (pair) {
        return el("option", { value: pair[0], text: pair[1] });
      }));
    var value = el("input", { className: "inv-input", maxlength: "200", placeholder: "For quantity: what the challan says" });
    var note = el("textarea", { className: "inv-input", rows: "3", maxlength: "1000", placeholder: "What the data team should look at" });
    body.appendChild(el("p", { text: "House " + house.number + (house.extra ? " (" + house.extra.text + ")" : "") + " · " + line.material.name + " · AVNI gives " +
      (house.quantity === null ? "no quantity" : house.quantity + " " + line.material.unit) }));
    body.appendChild(el("label", {}, ["What is wrong", what]));
    body.appendChild(el("label", {}, ["The right value", value]));
    body.appendChild(el("label", {}, ["Note", note]));
    body.appendChild(el("p", { className: "inv-hint", text: "The bill can still be entered while the data team answers." }));
    openModal("Ask the data team to correct AVNI", "Send", function () {
      return api("POST", URLS.request, { id: state.id, house: house.uuid, what: what.value, material: line.material.id,
                                         extra: house.extra ? house.extra.key : "", asked_value: value.value, note: note.value })
        .then(function () { say("Sent to the data team."); preview(); });
    });
    what.focus();
  }

  function noteBox(placeholder) {
    return el("textarea", { className: "inv-input", rows: "3", maxlength: "1000", placeholder: placeholder });
  }

  function askLine(row) { return row.text + (row.sent_back ? " (sent back to the field team on " + row.sent_back + ")" : ""); }

  // One thing to ask is named with its houses; several are named once each, their houses stand in the dialog.
  function askWords(rows) {
    if (rows.length === 1) { return askLine(rows[0]); }
    var words = [];
    rows.forEach(function (row) { if (words.indexOf(row.short) < 0) { words.push(row.short); } });
    words = words.map(function (text, index) { return index && text.indexOf("verify ") === 0 && words[index - 1].indexOf("verify ") === 0 ? text.slice(7) : text; });
    return words.length === 1 ? words[0] : words.slice(0, -1).join(", ") + " and " + words[words.length - 1];
  }

  function askChecks(rows, group) {
    var body = byId("inv-modal-body"), note = noteBox("If they should know something, such as when the vendor wants to be paid");
    var ticks = rows.map(function (row) {
      var tick = el("input", { type: "checkbox" });
      tick.checked = true;
      return tick;
    });
    clear(body);
    body.appendChild(el("p", {}, [el("strong", { text: "Challan " + group.challan.number }), " · " + group.challan.day + " · " + group.slum.name]));
    body.appendChild(el("p", { text: "Ask the data team to:" }));
    rows.forEach(function (row, index) {
      body.appendChild(el("label", { className: "inv-tick" }, [ticks[index], el("span", {}, [row.text,
        row.sent_back ? el("small", { text: "sent back to the field team on " + row.sent_back }) : null])]));
    });
    body.appendChild(el("label", {}, ["Note (optional)", note]));
    openModal("Ask the data team", "Send", function () {
      var papers = [];
      rows.forEach(function (row, index) { if (ticks[index].checked) { papers = papers.concat(row.papers); } });
      if (!papers.length) { return Promise.reject(new Error("Tick at least one")); }
      return api("POST", URLS.check_request, { papers: papers, id: state.id, note: note.value }).then(function () {
        say("Asked the data team. The challan stays here until they have verified it.");
        loadReady();
      });
    });
    note.focus();
  }

  function addNote(group) {
    var body = byId("inv-modal-body"), note = noteBox("What the people who check this challan should know");
    clear(body);
    body.appendChild(el("p", {}, [el("strong", { text: "Challan " + group.challan.number }), " · " + group.challan.day + " · " + group.slum.name]));
    body.appendChild(el("label", {}, ["Note", note]));
    body.appendChild(el("p", { className: "inv-hint", text: "It stands in the challan's history in Data verification, with your name." }));
    openModal("Add a note to the challan", "Save note", function () {
      return api("POST", URLS.check_request, { item: group.paper, id: state.id, kind: "note", note: note.value })
        .then(function () { say("Note saved on challan " + group.challan.number + "."); });
    });
    note.focus();
  }

  function skeleton(className) { return el("div", { className: "inv-skeleton " + (className || ""), "aria-hidden": "true" }); }

  function picture(url, alt, className, onReady) {
    var holder = el("div", { className: "inv-picture " + className }, [skeleton()]);
    var image = el("img", { alt: alt, className: "is-loading" });
    image.addEventListener("load", function () {
      image.className = "";
      var shimmer = holder.querySelector(".inv-skeleton");
      if (shimmer) { holder.removeChild(shimmer); }
      if (onReady) { onReady(); }
    });
    image.addEventListener("error", function () {
      clear(holder);
      holder.appendChild(el("p", { className: "inv-message is-bad", text: "This photo could not be loaded. Close and try again." }));
    });
    image.src = url;
    holder.appendChild(image);
    return holder;
  }

  function checkNow(paper, group) {
    var body = byId("inv-modal-body");
    var challan = group && group.challan;
    clear(body);
    openModal("Check the challan", null, null, true);
    var seq = state.seq.dialog;
    var head = el("p", { className: "inv-check-head" }, [el("strong", { text: challan ? "Challan " + challan.number : "Challan" }),
      challan ? " · " + challan.day : "", group ? " · " + group.slum.name + " · " + group.phase_name : ""]);
    var left = el("div", { className: "inv-check-photos" }, [skeleton("inv-skeleton--large"),
      el("div", { className: "inv-photos" }, [skeleton("inv-skeleton--thumb"), skeleton("inv-skeleton--thumb")])]);
    var right = el("div", { className: "inv-check-houses" }, [skeleton("inv-skeleton--line"), skeleton("inv-skeleton--line"),
      skeleton("inv-skeleton--line")]);
    body.appendChild(head);
    body.appendChild(el("div", { className: "inv-check" }, [left, right]));
    api("GET", path("item", paper.id)).then(function (data) {
      if (seq !== state.seq.dialog || byId("inv-modal").hidden) { return; }
      var item = data.item, seen = [], opened = {};
      var verify = el("button", { type: "button", className: "ws-btn ws-btn--primary", text: "Verify the challan and its houses", disabled: true });
      var blocked = null;
      var blockBox = el("div", { className: "inv-blockers" });
      var leftNote = el("p", { className: "inv-hint" });
      function allOpened() { return item.photos.length > 0 && item.photos.every(function (photo) { return opened[photo.url]; }); }
      function refresh() {
        verify.disabled = !allOpened() || blocked === null || blocked.length > 0;
        var count = item.photos.filter(function (photo) { return opened[photo.url]; }).length;
        leftNote.textContent = item.photos.length ? "Photos looked at: " + count + " of " + item.photos.length +
          (allOpened() ? "" : ". Click each one to see it large.") : "";
      }
      if (!challan) {
        head.appendChild(document.createTextNode(item.label + " · " + item.slum + (item.phase_name ? " · " + item.phase_name : "")));
      }
      clear(left);
      var large = el("div", { className: "inv-large" }), thumbs = el("div", { className: "inv-photos" });
      left.appendChild(large);
      left.appendChild(thumbs);
      left.appendChild(leftNote);
      if (!item.photos.length) {
        large.appendChild(el("p", { className: "inv-message is-bad", text: "AVNI has no photo of this challan. It cannot be checked here: use Ask data team." }));
      } else {
        large.appendChild(skeleton("inv-skeleton--large"));
      }
      item.photos.forEach(function (photo, index) {
        var slot = el("button", { type: "button", className: "inv-thumb", "aria-label": "Open photo " + (index + 1) + " large" }, [skeleton("inv-skeleton--thumb")]);
        thumbs.appendChild(slot);
        api("GET", URLS.photo + "?item=" + encodeURIComponent(item.id) + "&u=" + encodeURIComponent(photo.url)).then(function (signed) {
          if (seq !== state.seq.dialog) { return; }
          clear(slot);
          slot.appendChild(picture(signed.url, photo.q || "Challan photo " + (index + 1), "inv-picture--thumb"));
          function show() {
            opened[photo.url] = true;
            Array.prototype.forEach.call(thumbs.children, function (node) { node.classList.remove("is-current"); });
            slot.classList.add("is-current", "is-seen");
            clear(large);
            large.appendChild(picture(signed.url, photo.q || "Challan photo " + (index + 1), "inv-picture--large"));
            refresh();
          }
          slot.addEventListener("click", show);
          if (index === 0) { show(); }
        }, function (error) { clear(slot); slot.appendChild(el("span", { className: "inv-message is-bad", text: error.message })); });
      });
      refresh();
      clear(right);
      right.appendChild(blockBox);
      blockBox.appendChild(el("p", { className: "ws-muted", text: "Checking whether you can verify this challan here…" }));
      api("GET", path("direct_check", item.id)).then(function (answer) {
        if (seq !== state.seq.dialog) { return; }
        blocked = answer.blockers;
        clear(blockBox);
        if (blocked.length) {
          blockBox.className = "inv-blockers is-blocked";
          blockBox.appendChild(el("strong", { text: "This challan cannot be verified here yet" }));
          blocked.forEach(function (blocker) {
            var line = el("p", { text: blocker.text });
            if (blocker.houses && blocker.houses.length && group) {
              line.appendChild(el("span", { className: "inv-blocker-houses" }, blocker.houses.map(function (number) {
                return el("a", { href: URLS.household.replace("/0/HOUSE/", "/" + encodeURIComponent(group.slum.id) + "/" +
                  encodeURIComponent(number) + "/"), target: "_blank", rel: "noopener", text: "House " + number });
              })));
            }
            blockBox.appendChild(line);
          });
          blockBox.appendChild(el("p", { className: "ws-muted", text: answer.waiting_for && blocked.some(function (one) { return one.waiting_for; }) ?
            "It is their turn to check it. Close this and add a note if they should know something." :
            "Close this and come back once it is sorted. Ask data team tells them to do it first." }));
        } else {
          blockBox.className = "inv-blockers is-clear";
          blockBox.appendChild(el("p", { text: "You can verify this challan here: open every photo, then Verify. It can go on a bill once every level has checked it, and every house has its agreement and its monitoring visit verified." }));
        }
        refresh();
      }, function (error) {
        if (seq !== state.seq.dialog) { return; }
        blocked = [{ text: error.message }];
        clear(blockBox);
        blockBox.className = "inv-blockers is-blocked";
        blockBox.appendChild(el("p", { text: error.message }));
        refresh();
      });
      function tick(finding, prefix, where) {
        var box = el("input", { type: "checkbox" });
        box.addEventListener("change", function () {
          seen = seen.filter(function (code) { return code !== finding.code; });
          if (box.checked) { seen.push(finding.code); }
        });
        where.appendChild(el("label", { className: "inv-tick" }, [box, prefix + finding.text + " (seen)"]));
      }
      right.appendChild(el("h3", { text: "Houses on this challan (" + data.houses.length + ")" }));
      var list = el("table", { className: "inv-table inv-house-list" }, [el("thead", {}, [el("tr", {}, [
        el("th", { text: "House" }), el("th", { text: "Head of household" })])])]);
      var rows = el("tbody");
      data.houses.forEach(function (house) {
        var cell = el("td", {}, [house.head || "—"]);
        var file = group ? URLS.household.replace("/0/HOUSE/", "/" + encodeURIComponent(group.slum.id) + "/" +
          encodeURIComponent(house.number) + "/") : null;
        rows.appendChild(el("tr", {}, [el("td", {}, [file ? el("a", { href: file, target: "_blank", rel: "noopener",
          title: "Household page: agreement, monitoring by phase (link a visit or accept without one)" }, [el("strong", { text: house.number })]) :
          el("strong", { text: house.number })]), cell]));
        if (house.line) { house.line.findings.forEach(function (finding) { tick(finding, "", cell); }); }
      });
      if (!data.houses.length) { rows.appendChild(el("tr", {}, [el("td", { colspan: "2", className: "inv-muted", text: "No house is on this challan in AVNI." })])); }
      list.appendChild(rows);
      right.appendChild(list);
      if ((item.findings || []).length) {
        right.appendChild(el("h3", { text: "The system found" }));
        item.findings.forEach(function (finding) { tick(finding, "", right); });
      }
      right.appendChild(el("p", { className: "inv-hint", text: "This check is for the challan and the houses on it. Agreements and monitoring visits are checked in Data verification (click a house number to open its page)." }));
      right.appendChild(verify);
      verify.addEventListener("click", function () {
        verify.disabled = true;
        api("POST", path("verify_direct", item.id), { fingerprint: item.fingerprint, seen: seen }).then(function (answer) {
          closeModal();
          var fresh = answer.done && !answer.left.length ? challan : null;
          loadReady(function () {
            var now = fresh ? (state.ready || []).filter(function (item) { return item.challan && item.challan.uuid === fresh.uuid; })[0] : null;
            if (now && now.state === "ready" && !ticked(now)) {
              state.groups.push({ challan: fresh.uuid });
              drawChips();
              changed();
              say("Verified and added to this bill.");
            } else if (!answer.done) {
              say("Checked. The challan now waits for " + (answer.waiting_for || "the next level") + "; it can be added after that.");
            } else if (answer.left.length) {
              say("Checked, but house " + answer.left.join(", ") + " is still to be checked in Data verification, so the challan is not added yet.");
            } else {
              say("Verified. The challan still waits under Check before adding: " + (now && now.waiting.length ? now.waiting[0] : "see its reasons") + ".");
            }
          });
        }, function (error) {
          refresh();
          var old = right.querySelector(".inv-modal-error");
          if (old) { right.removeChild(old); }
          right.appendChild(el("p", { className: "inv-message is-bad inv-modal-error", text: error.message }));
        });
      });
    }, function (error) { if (seq === state.seq.dialog) { clear(body); body.appendChild(el("p", { className: "inv-message is-bad", text: error.message })); } });
  }

  // ---------- saving ----------

  function showKind(invoice) {
    var kind = byId("inv-kind");
    kind.textContent = (invoice.bill_number ? "Bill " + invoice.bill_number : "Draft bill") + ", " +
      (invoice.is_practice ? "trial" : String(invoice.status_name).toLowerCase());
    kind.className = "ws-kind ws-kind--existing";
  }

  function stored(invoice, edits) {
    var wasNew = !state.id;
    state.id = invoice.id;
    state.version = invoice.version;
    state.status = invoice.status;
    state.dirty = edits !== undefined && edits !== state.edits;
    var now = new Date();
    byId("inv-saved").textContent = (invoice.is_practice ? "Trial · saved " : invoice.status === "draft" ? "Draft saved " :
      invoice.status_name + " · saved ") +
      ("0" + now.getHours()).slice(-2) + ":" + ("0" + now.getMinutes()).slice(-2) + (state.dirty ? " · newer changes not saved yet" : "");
    if (wasNew && window.history && window.history.replaceState) { window.history.replaceState(null, "", path("invoice", invoice.id)); }
    state.practice = !!invoice.is_practice;
    state.canReal = !!invoice.can_make_real;
    showKind(invoice);
    applyLock();
    document.dispatchEvent(new CustomEvent("invoice-saved", { detail: invoice }));
  }

  var FIELD_OF = { A18: "inv-total", A19: "reason", A20: "inv-number", A21: "inv-date", A12: "inv-lines", A14: "inv-lines", A31: "inv-lines", A32: "inv-lines",
                   A16: "inv-lines", A17: "inv-lines", A25: "inv-lines", A13: "inv-remarks" };

  function fieldOf(code, text) {
    if (FIELD_OF[code]) { return FIELD_OF[code]; }
    if (/^A([1-9]|1[01])$/.test(code || "")) { return "inv-chips"; }
    if (/bill number|number printed/i.test(text)) { return "inv-number"; }
    if (/date/i.test(text)) { return "inv-date"; }
    if (/total/i.test(text)) { return "inv-total"; }
    if (/transport|loading/i.test(text)) { return "inv-transport"; }
    if (/challan|house/i.test(text)) { return "inv-chips"; }
    return "inv-remarks";
  }

  function fieldNode(name, code) {
    if (name === "reason") { return document.querySelector("[data-reason='" + code + "']") || byId("inv-remarks"); }
    return byId(name);
  }

  function clearProblems() {
    Array.prototype.forEach.call(document.querySelectorAll(".is-problem"), function (node) { node.classList.remove("is-problem"); });
    Array.prototype.forEach.call(document.querySelectorAll(".ws-error"), function (node) { node.parentNode.removeChild(node); });
  }

  function goTo(node) {
    if (!node) { return; }
    node.scrollIntoView({ block: "center", behavior: "smooth" });
    var input = /^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName) ? node : node.querySelector("input, select, textarea, button");
    if (input) { setTimeout(function () { input.focus(); }, 250); }
  }

  function showProblems(title, problems) {
    clearProblems();
    problems.forEach(function (problem) {
      var node = fieldNode(problem.field, problem.code);
      var holder = node && (node.closest(".ws-field") || node);
      if (holder) {
        holder.classList.add("is-problem");
        if (holder.classList.contains("ws-field")) { holder.appendChild(el("small", { className: "ws-error", text: problem.text })); }
      }
    });
    var body = byId("inv-modal-body");
    clear(body);
    var list = el("ul", { className: "inv-problems" });
    problems.forEach(function (problem) {
      var show = el("button", { type: "button", className: "ws-btn ws-btn--small", text: "Show me" });
      show.addEventListener("click", function () { closeModal(); goTo(fieldNode(problem.field, problem.code)); });
      list.appendChild(el("li", {}, [el("span", { text: problem.text }), show]));
    });
    body.appendChild(list);
    openModal(title, "Show the first one", function () { goTo(fieldNode(problems[0].field, problems[0].code)); return Promise.resolve(); });
  }

  function problemsOf(error) {
    var found = gathered(((error.data && error.data.remarks) || []).filter(function (remark) {
      return remark.kind === "stop" || remark.kind === "reason";
    })).map(function (group) {
      return { code: group.code, text: group.title + (group.help ? ". " + group.help : ""), field: fieldOf(group.code, group.text) };
    });
    return found.length ? found : [{ code: "", text: error.message, field: fieldOf("", error.message) }];
  }

  function firstStop(remarks) {
    var stops = gathered((remarks || []).filter(function (remark) { return remark.kind === "stop" || remark.kind === "reason"; }));
    return stops.length ? stops[0].title + (stops.length > 1 ? " (and " + (stops.length - 1) + " more)" : "") : "";
  }

  function save(finish) {
    if (locked()) { return Promise.resolve(); }
    if (pendingKeys().length) {
      askQuantityReason(function () { save(finish); });
      return Promise.resolve();
    }
    if (finish) { state.tried = true; }
    if (state.saving) {
      if (finish) { state.queued = true; say("Entering the bill after the save in progress…"); }
      return Promise.resolve();
    }
    if (dateProblem()) {
      say(dateProblem(), true);
      showProblems("Check the bill date", [{ code: "", text: dateProblem(), field: "inv-date" }]);
      return Promise.resolve();
    }
    clearTimeout(saveTimer);
    state.saving = true;
    say(finish ? "Entering the bill…" : "Saving…");
    var edits = state.edits;
    return api("POST", URLS.save, form(finish)).then(function (data) {
      state.saving = false;
      stored(data.invoice, edits);
      say(finish ? (data.invoice.status === "entered" ? "Bill entered." : "Saved.") : "");
      if (finish && data.invoice.status === "entered") { enteredPopup(data.invoice); }
      drawRemarks(data.remarks);
      loadReady();
      if (state.queued) { state.queued = false; return save(true); }
      if (state.dirty && state.status === "draft") { saveTimer = setTimeout(autosave, QUIET); }
    }, function (error) {
      state.saving = false;
      state.queued = false;
      if (finish && error.status !== 0 && error.status !== 401) {
        showProblems(error.status === 409 && !(error.data && error.data.remarks && error.data.remarks.length) ?
          (/changed this bill/.test(error.message) ? "This bill changed" : "The bill is not saved") : "The bill is not entered yet",
          problemsOf(error));
      }
      var why = error.data && firstStop(error.data.remarks);
      say(error.message + (why && why !== error.message ? ": " + why : ""), true);
      if (error.data && error.data.remarks) { drawRemarks(error.data.remarks); }
      if (((error.data && error.data.remarks) || []).some(function (remark) { return remark.code === "A36"; })) { preview(); }
    });
  }

  function autosave() {
    if (dateProblem()) { return; }
    if (state.status === "draft" && state.dirty && !locked() && !pendingKeys().length && state.groups.length &&
        byId("inv-number").value.trim()) { save(false); }
  }

  function act(name, body, done) {
    return api("POST", path(name, state.id), body || {}).then(function (data) {
      reopened(data.invoice);
      say(done);
    }, function (error) {
      var why = error.data && firstStop(error.data.remarks);
      say(error.message + (why && why !== error.message ? ": " + why : ""), true);
      throw error;
    });
  }

  function askReason(title, button, then) {
    var body = byId("inv-modal-body");
    clear(body);
    var input = el("textarea", { className: "inv-input", rows: "3", maxlength: "1000", placeholder: "Why? (at least 10 characters)" });
    body.appendChild(el("label", {}, ["Reason, kept in the history", input]));
    openModal(title, button, function () {
      if (input.value.trim().length < 10) { return Promise.reject({ message: "Write why (at least 10 characters)." }); }
      return then(input.value);
    });
    input.focus();
  }

  function showHistory() {
    api("GET", path("history", state.id)).then(function (data) {
      var body = byId("inv-modal-body");
      clear(body);
      data.events.forEach(function (event) {
        body.appendChild(el("div", { className: "inv-remark" }, [
          el("strong", { text: event.kind }), " · " + event.by + " · " + event.at,
          event.comment ? el("div", { text: event.comment }) : null,
          event.after && event.after.bill_total ? el("div", { className: "inv-hint",
            text: "Total on the bill " + rupees(event.after.bill_total) + " · " + event.after.status }) : null
        ]));
      });
      openModal("History of this bill", null, null);
    }, function (error) { say(error.message, true); });
  }

  // ---------- the dialog ----------

  var modalOk = null;

  function enteredPopup(invoice) {
    var body = byId("inv-modal-body");
    clear(body);
    body.appendChild(el("p", { className: "ws-entered", text: "Bill " + (invoice.bill_number || "") + " of " + DATA.vendor_name + " is entered" +
      (invoice.bill_total ? ": " + rupees(invoice.bill_total) : "") + (invoice.is_practice ? " (trial)" : "") + "." }));
    body.appendChild(el("p", { className: "ws-muted", text: "Go to New invoice to pick the next vendor's bill, or stay on this bill to check it." }));
    openModal("Bill entered", "Go to New invoice", function () {
      window.location.href = URLS.desk;
      return Promise.resolve();
    }, false, "Stay on this bill");
  }

  function openModal(title, okText, onOk, wide, closeText) {
    state.seq.dialog += 1;
    document.querySelector(".inv-modal-actions [data-close]").textContent = closeText || "Close";
    byId("inv-modal-title").textContent = title;
    document.querySelector(".inv-modal-box").classList.toggle("inv-modal-box--wide", !!wide);
    var ok = byId("inv-modal-ok");
    ok.hidden = !onOk;
    ok.disabled = false;
    ok.textContent = okText || "OK";
    modalOk = onOk;
    byId("inv-modal").hidden = false;
  }

  function closeModal() { byId("inv-modal").hidden = true; modalOk = null; state.seq.dialog += 1; }

  function pressOk() {
    if (!modalOk) { return; }
    var ok = byId("inv-modal-ok");
    ok.disabled = true;
    Promise.resolve().then(modalOk).then(closeModal, function (error) {
      ok.disabled = false;
      var body = byId("inv-modal-body"), old = body.querySelector(".inv-modal-error");
      if (old) { body.removeChild(old); }
      body.appendChild(el("p", { className: "inv-message is-bad inv-modal-error", text: (error && error.message) || MESSAGES[500] }));
    });
  }

  // ---------- buttons and the lock ----------

  function drawButtons() {
    var saved = !!state.id;
    byId("inv-save").hidden = locked() || state.status === "entered";
    byId("inv-enter").hidden = locked();
    byId("inv-enter").textContent = state.status === "entered" ? "Save changes (Ctrl+S)" : "Enter the bill (Ctrl+S)";
    byId("inv-cancel").hidden = !saved || state.status === "cancelled" || state.status === "draft" ||
      (state.status === "paid" && !DATA.superuser);
    byId("inv-discard").hidden = state.status !== "draft" || !saved || state.practice;
    byId("inv-delete").hidden = !saved || !state.practice;
    byId("inv-real").hidden = !state.canReal;
    if (DATA.mode === 0) { byId("inv-save").hidden = true; byId("inv-enter").hidden = true; }
    byId("inv-history").hidden = !saved;
  }

  function applyLock() {
    var note = byId("inv-locked");
    note.hidden = !locked();
    note.textContent = state.status === "paid" ? "Paid: this bill is locked." :
      (state.status === "cancelled" ? "Cancelled: kept as history; its houses can be billed again." : "");
    ["inv-number", "inv-date", "inv-total", "inv-transport", "inv-loading", "inv-slum", "inv-phase", "inv-toilet"].forEach(function (id) {
      byId(id).disabled = locked();
    });
    byId("ws-checks-title").textContent = locked() ? "Saved with this bill" : "Ready to enter?";
    byId("ws-checks-note").hidden = locked();
    byId("inv-days").hidden = locked();
    drawButtons();
    drawChips();
    drawTodo();
  }

  // ---------- start ----------

  function fill(invoice) {
    state.groups = invoice.groups; state.reasons = invoice.reasons || {}; state.picks = invoice.sponsor_projects || {};
    state.quantities = invoice.quantities || {};
    byId("inv-number").value = invoice.bill_number;
    byId("inv-date").value = fromIso(invoice.bill_date);
    byId("inv-total").value = invoice.bill_total || "";
    byId("inv-transport").value = invoice.transport || "0";
    byId("inv-loading").value = invoice.loading || "0";
  }

  function reopened(invoice) {      // locked now, or not any more: the page shows the bill as the server has it
    fill(invoice);
    stored(invoice);
    preview();
    loadReady();
  }

  function start() {
    byId("inv-date").value = plainDay(new Date());
    fillSlums();
    ["cycle", "from", "to"].forEach(function (name) { dateField(name).addEventListener("change", drawDates); });
    var invoice = DATA.invoice;
    if (invoice) {
      state.id = invoice.id; state.version = invoice.version; state.status = invoice.status;
      fill(invoice);
      state.practice = !!invoice.is_practice;
      state.canReal = !!invoice.can_make_real;
      byId("inv-saved").textContent = invoice.is_practice ? "Trial" : invoice.status_name;
    }
    applyLock();
    loadReady();
    ["inv-number", "inv-date", "inv-total", "inv-transport", "inv-loading"].forEach(function (id) { byId(id).addEventListener("input", changed); });
    byId("inv-date").addEventListener("input", function () {
      state.dateTouched = true;
      if (!dateProblem() && /bill date|calendar|cannot be right/.test(byId("inv-message").textContent)) { say(""); }
    });
    byId("inv-date").addEventListener("blur", function () {
      var iso = isoDay(byId("inv-date").value);
      byId("inv-date").title = iso ? shownDay(iso) : "";
      if (dateProblem()) { say(dateProblem(), true); }
    });
    byId("inv-toilet").addEventListener("click", loadToilet);
    byId("inv-save").addEventListener("click", function () { save(false); });
    byId("inv-enter").addEventListener("click", function () { save(true); });
    function saveFirst() {
      if (state.dirty && !locked()) { say("Save the changes first (Ctrl+S), then do this.", true); return true; }
      return false;
    }
    document.addEventListener("invoice-paying", function (event) { if (saveFirst()) { event.preventDefault(); } });
    document.addEventListener("invoice-marked", function (event) {
      if (event.detail.status !== state.status) { reopened(event.detail); }
    });
    byId("inv-cancel").addEventListener("click", function () {
      if (saveFirst()) { return; }
      askReason("Cancel this bill", "Cancel the bill", function (reason) { return act("cancel", { reason: reason }, "Cancelled."); });
    });
    byId("inv-discard").addEventListener("click", function () {
      openModal("Throw away this draft?", "Throw away", function () {
        return act("discard", {}, "Draft thrown away.").then(function () { window.location.href = URLS.desk + "?city=" + DATA.city; });
      });
      byId("inv-modal-body").textContent = "The draft is kept in the history as cancelled; its houses are free again.";
    });
    byId("inv-real").addEventListener("click", function () {
      if (saveFirst()) { return; }
      openModal("Make this a real bill?", "Make it real", function () {
        return api("POST", path("real", state.id), {}).then(function (data) {
          stored(data.invoice);
          say("This is now a real, entered bill.");
          preview();
        }, function (error) {
          setTimeout(function () { showProblems("This trial bill cannot be made real yet", problemsOf(error)); }, 0);
        });
      });
      byId("inv-modal-body").textContent = "Every check of a real bill runs again: the challans, the houses, the total, and " +
        "whether the same bill was already entered in the old screen.";
    });
    byId("inv-delete").addEventListener("click", function () {
      openModal("Delete this trial bill?", "Delete", function () {
        return api("POST", path("delete", state.id), {}).then(function (data) {
          state.dirty = false;
          window.location.href = data.next + "&city=" + DATA.city;
        });
      });
      byId("inv-modal-body").textContent = "The trial bill, its lines and its history go. One line stays in Admin, Deleted trial bills.";
    });
    byId("inv-edit-qty").addEventListener("click", toggleEditing);
    byId("inv-edit-cancel").addEventListener("click", cancelEditing);
    byId("inv-history").addEventListener("click", showHistory);
    byId("inv-modal-ok").addEventListener("click", pressOk);
    Array.prototype.forEach.call(document.querySelectorAll("[data-close]"), function (node) { node.addEventListener("click", closeModal); });
    document.addEventListener("keydown", function (event) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (byId("inv-modal").hidden) { save(true); }
      }
      if (event.key === "Escape" && !byId("inv-modal").hidden) { closeModal(); }
    });
    window.addEventListener("beforeunload", function (event) {
      if (state.dirty && !locked()) { event.preventDefault(); event.returnValue = ""; }
    });
    byId(invoice ? "inv-total" : "inv-number").focus();
  }

  start();
}());
