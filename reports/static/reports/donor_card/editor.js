/* Donor report card editor: fields on the left, the real card on the right.
 * Loaded by reports/templates/reports/donor_report/editor.html. The card is the server's HTML shown in an
 * iframe; this script copies typed text between the fields and the card, saves about a second after the
 * last change, and puts the server's redrawn card back. Stored values are only ever set with
 * textContent / value. layout.js adds the "Adjust layout" mode through window.donorCard. */
(function () {
  "use strict";
  var page = document.getElementById("dc-page");
  if (!page) return;

  var data = JSON.parse(document.getElementById("donor-card-data").textContent);
  var frame = document.getElementById("card-frame");
  var sheet = document.getElementById("dc-sheet");
  var stage = document.getElementById("dc-stage");
  var statusLine = document.getElementById("dc-status");
  var fitLine = document.getElementById("dc-fit");
  var CARD_WIDTH = 794;
  var CARD_HEIGHT = 1123;
  var SAVE_AFTER = 900;
  var RETRY_AFTER = 5000;
  var FRAME_STYLE =
    "html{background:transparent}body{margin:0}" +
    "[data-field]{cursor:text;border-radius:3px}" +
    "[data-field]:hover{outline:1px dashed #3d6a96;outline-offset:3px}" +
    ".photo-caption [data-field]{display:block;min-height:13px}" +
    "[data-field=remarks]{display:inline-block;min-width:240px;min-height:1.2em}" +
    ".dc-focus{outline:2px solid #3d6a96 !important;outline-offset:4px}" +
    "[data-field][contenteditable]:focus{outline:2px solid #e8b923 !important;outline-offset:4px;background:#fffbe8}";

  var seen = data.seen;
  var photos = data.photos;
  var changes = {};
  var saveTimer = null;
  var stopped = false;
  var waitingCard = null;
  var held = false;
  var focusedField = null;
  var queue = Promise.resolve();
  var settingsSlums = null;
  var mode = "edit";

  /* ---------- small helpers ---------- */

  function frameDocument() {
    return frame.contentDocument;
  }

  function onCard(selector) {
    var doc = frameDocument();
    return doc ? doc.querySelector(selector) : null;
  }

  function cardField(key) {
    return onCard('[data-field="' + key + '"]');
  }

  function leftField(key) {
    return page.querySelector('.dc-fields [data-field="' + key + '"]');
  }

  function setStatus(text) {
    statusLine.textContent = text;
  }

  function say(text, withReload) {
    var box = document.getElementById("dc-message");
    document.getElementById("dc-message-text").textContent = text;
    document.getElementById("dc-reload").hidden = !withReload;
    box.hidden = !text;
  }

  function isNumberField(key) {
    return key !== "remarks" && key.indexOf("caption:") !== 0;
  }

  /* ---------- changes and saving ---------- */

  function merge(into, from) {
    Object.keys(from).forEach(function (name) {
      var value = from[name];
      if (value && typeof value === "object" && !Array.isArray(value) && name !== "layout") {
        into[name] = Object.assign({}, value, into[name] || {});
      } else if (!(name in into)) {
        into[name] = value;
      }
    });
    return into;
  }

  function note(group, key, value) {
    if (group) {
      changes[group] = changes[group] || {};
      changes[group][key] = value;
    } else {
      changes[key] = value;
    }
    schedule();
  }

  function noteField(key, text) {
    if (key === "remarks") note(null, "remarks", text);
    else if (key.indexOf("caption:") === 0) note("captions", key.slice(8), text);
    else note("values", key, text);
  }

  function schedule() {
    if (stopped) return;
    setStatus("Draft · not saved yet");
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(save, SAVE_AFTER);
  }

  function inTurn(job) {
    queue = queue.then(job, job);
    return queue;
  }

  function post(url, body, isForm) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: isForm ? {} : { "Content-Type": "application/json" },
      body: isForm ? body : JSON.stringify(body)
    });
  }

  function photoIds(list) {
    return list.map(function (photo) { return photo.id; }).join(",");
  }

  // The photo boxes are rebuilt only when a photo was added, removed or moved: rebuilding them on every
  // save would take the cursor out of a caption being typed.
  function taken(answer, body) {
    seen = body.seen;
    if (body.photos && photoIds(body.photos) !== photoIds(photos)) {
      photos = body.photos;
      drawPhotos();
    }
    drawCard(body.card_html);
    return answer;
  }

  function save() {
    window.clearTimeout(saveTimer);
    return inTurn(function () {
      if (stopped || !Object.keys(changes).length) return null;
      var sending = changes;
      changes = {};
      setStatus("Saving…");
      return post(data.urls.save, Object.assign({ seen: seen }, sending))
        .then(function (answer) {
          if (answer.status === 409) {
            return answer.json().then(function (body) {
              stopped = true;
              setStatus("Not saved");
              say(body.message, true);
            });
          }
          if (!answer.ok) throw new Error("save " + answer.status);
          return answer.json().then(function (body) {
            taken(answer, body);
            showProblems(body.problems || {});
            say("", false);
            setStatus(Object.keys(changes).length ? "Draft · not saved yet" : "Draft · saved " + body.saved_at);
          });
        })
        .catch(function () {
          changes = merge(changes, sending);
          setStatus("Not saved yet — trying again");
          window.clearTimeout(saveTimer);
          saveTimer = window.setTimeout(save, RETRY_AFTER);
        });
    });
  }

  /* Runs the job once everything typed is saved. If a save failed, or the month was changed by someone
   * else, the job is not run: finishing or sending a PDF would otherwise leave the last edits out. */
  function afterSave(job, blocked) {
    save();
    return inTurn(function () {
      if (stopped || Object.keys(changes).length) {
        if (!stopped) say("Your last changes are not saved yet, so this was not done. Try again once the page says saved.", false);
        if (blocked) blocked();
        return null;
      }
      return job();
    });
  }

  function showProblems(problems) {
    page.querySelectorAll(".dc-fields .dc-bad").forEach(function (field) {
      field.classList.remove("dc-bad");
      field.removeAttribute("aria-invalid");
      field.title = "";
    });
    page.querySelectorAll(".dc-fields .dc-problem").forEach(function (line) { line.remove(); });
    Object.keys(problems).forEach(function (key) {
      var field = leftField(key);
      if (!field) return;
      var line = document.createElement("p");
      line.className = "dc-problem";
      line.textContent = problems[key];
      field.classList.add("dc-bad");
      field.setAttribute("aria-invalid", "true");
      field.title = problems[key];
      (field.closest(".dc-row, td, .dc-photo, .dc-box-body") || field.parentNode).appendChild(line);
    });
  }

  /* ---------- the card ---------- */

  function drawCard(html) {
    var doc = frameDocument();
    var active = doc && doc.activeElement;
    if (held || (active && active.isContentEditable)) {
      waitingCard = html;
      return;
    }
    waitingCard = null;
    var fresh = new DOMParser().parseFromString(html, "text/html").querySelector(".container");
    var old = onCard(".container");
    if (!fresh || !old) return;
    old.replaceWith(doc.importNode(fresh, true));
    cardDrawn();
  }

  function cardDrawn() {
    if (focusedField) highlight(focusedField);
    measure();
    page.dispatchEvent(new CustomEvent("dc:drawn"));
  }

  function highlight(key) {
    var doc = frameDocument();
    if (!doc) return;
    doc.querySelectorAll(".dc-focus").forEach(function (el) { el.classList.remove("dc-focus"); });
    focusedField = key;
    var target = key && cardField(key);
    if (!target) return;
    target.classList.add("dc-focus");
    var box = target.getBoundingClientRect();
    var scale = currentScale();
    var top = box.top * scale;
    if (top < stage.scrollTop || top > stage.scrollTop + stage.clientHeight - 60) {
      stage.scrollTo({ top: Math.max(0, top - 120), behavior: "smooth" });
    }
  }

  function measure() {
    var box = onCard(".container");
    if (!box) return;
    var footer = box.querySelector(".footer");
    var limit = footer ? footer.getBoundingClientRect().top : box.getBoundingClientRect().bottom;
    var bottom = 0;
    Array.prototype.forEach.call(box.children, function (child) {
      if (child !== footer) bottom = Math.max(bottom, child.getBoundingClientRect().bottom);
    });
    window.donorCardFits = bottom <= limit + 1;
    fitLine.textContent = window.donorCardFits
      ? "Fits one page."
      : "The card is longer than one page — shorten the remarks or show fewer rows.";
    fitLine.classList.toggle("dc-fit-long", !window.donorCardFits);
  }

  function editOnCard(target) {
    var key = target.dataset.field;
    try { target.contentEditable = "plaintext-only"; } catch (e) { target.contentEditable = "true"; }
    if (target.contentEditable !== "plaintext-only") target.contentEditable = "true";
    target.focus();
    var left = leftField(key);
    if (left) {
      var box = left.closest("details");
      while (box) {
        box.open = true;
        box = box.parentElement && box.parentElement.closest("details");
      }
      left.classList.add("dc-linked");
      left.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  function typedOnCard(target) {
    var key = target.dataset.field;
    var text = target.textContent;
    var left = leftField(key);
    if (left) {
      left.value = text;
      fieldTouched(left);
    }
    noteField(key, text);
  }

  function wireFrame() {
    var doc = frameDocument();
    var style = doc.createElement("style");
    style.textContent = FRAME_STYLE;
    doc.head.appendChild(style);

    doc.addEventListener("click", function (event) {
      if (mode !== "edit") return;
      var link = event.target.closest("a");
      if (link) event.preventDefault();
      var field = event.target.closest("[data-field]");
      if (field) {
        if (!field.isContentEditable) editOnCard(field);
        return;
      }
      var block = event.target.closest("[data-block]");
      var part = block && { title: "wording", donor_logo: "logo", deliverable_name: "deliverables",
                            beneficiary_text: "beneficiaries", work_table: "work",
                            donor_details: "project" }[block.dataset.block.split(":")[0]];
      if (part) openSettings(part);
    });

    doc.addEventListener("beforeinput", function (event) {
      var field = event.target.closest && event.target.closest("[data-field]");
      if (!field) return;
      var key = field.dataset.field;
      if (event.inputType === "insertParagraph" || event.inputType === "insertLineBreak") {
        if (key !== "remarks") event.preventDefault();
        return;
      }
      if (isNumberField(key) && event.data && /[^0-9]/.test(event.data)) event.preventDefault();
    });

    doc.addEventListener("paste", function (event) {
      var field = event.target.closest && event.target.closest("[data-field]");
      if (!field) return;
      event.preventDefault();
      var text = (event.clipboardData || window.clipboardData).getData("text");
      if (isNumberField(field.dataset.field)) text = text.replace(/[^0-9]/g, "");
      else if (field.dataset.field !== "remarks") text = text.replace(/\s+/g, " ");
      doc.execCommand("insertText", false, text);
    });

    doc.addEventListener("input", function (event) {
      var field = event.target.closest && event.target.closest("[data-field]");
      if (field) typedOnCard(field);
    });

    doc.addEventListener("keydown", function (event) {
      var field = event.target.closest && event.target.closest("[data-field]");
      if (!field) return;
      if (event.key === "Escape" || (event.key === "Enter" && field.dataset.field !== "remarks")) {
        event.preventDefault();
        field.blur();
      }
    });

    doc.addEventListener("focusout", function (event) {
      var field = event.target.closest && event.target.closest("[data-field]");
      if (!field) return;
      field.removeAttribute("contenteditable");
      page.querySelectorAll(".dc-linked").forEach(function (el) { el.classList.remove("dc-linked"); });
      if (waitingCard) drawCard(waitingCard);
    });

    doc.addEventListener("load", function () { measure(); }, true);
    cardDrawn();
    page.dispatchEvent(new CustomEvent("dc:ready"));
  }

  /* ---------- the fields ---------- */

  function fieldTouched(field) {
    var key = field.dataset.field;
    if (key === "remarks") {
      document.getElementById("dc-remarks-count").textContent = field.value.length + " of " + field.maxLength;
    }
    if (field.dataset.previous !== undefined) {
      var hint = page.querySelector('[data-hint-for="' + key + '"]');
      var lower = /^[0-9]+$/.test(field.value) && Number(field.value) > 0 && Number(field.value) < Number(field.dataset.previous);
      if (hint) hint.textContent = "last month " + field.dataset.previous + (lower ? " · lower than last month" : "");
    }
  }

  function wireFields() {
    var fields = document.getElementById("dc-fields");

    fields.addEventListener("input", function (event) {
      var field = event.target;
      var key = field.dataset && field.dataset.field;
      if (!key) return;
      if (isNumberField(key) && /[^0-9]/.test(field.value)) field.value = field.value.replace(/[^0-9]/g, "");
      var target = cardField(key);
      if (target) target.textContent = field.value;
      fieldTouched(field);
      noteField(key, field.value);
    });

    fields.addEventListener("focusin", function (event) {
      var key = event.target.dataset && event.target.dataset.field;
      if (key) highlight(key);
    });

    fields.addEventListener("focusout", function (event) {
      if (event.target.dataset && event.target.dataset.field) highlight(null);
    });

    fields.addEventListener("click", function (event) {
      var part = event.target.dataset && event.target.dataset.openSettings;
      if (part) openSettings(part);
    });

    fields.querySelectorAll("[data-field]").forEach(fieldTouched);
  }

  /* ---------- photos ---------- */

  function drawPhotos() {
    var list = document.getElementById("dc-photos");
    var dragged = null;
    document.getElementById("dc-photo-count").textContent = photos.length + " of " + data.photo_slots;
    document.getElementById("dc-drop").hidden = photos.length >= data.photo_slots;
    list.replaceChildren.apply(list, photos.map(function (photo, index) {
      var item = document.createElement("div");
      var image = document.createElement("img");
      var caption = document.createElement("input");
      var remove = document.createElement("button");
      item.className = "dc-photo";
      item.draggable = true;
      image.src = photo.src;
      image.alt = "Photo " + (index + 1);
      caption.type = "text";
      caption.maxLength = 60;
      caption.placeholder = "Caption, e.g. Gholai Nagar — toilet";
      caption.value = photo.caption;
      caption.dataset.field = "caption:" + photo.id;
      caption.setAttribute("aria-label", "Caption for photo " + (index + 1));
      caption.addEventListener("input", function () { photo.caption = caption.value; });
      remove.type = "button";
      remove.className = "dc-link";
      remove.textContent = "Remove";
      remove.addEventListener("click", function () { removePhoto(photo.id); });
      item.addEventListener("dragstart", function () { dragged = index; item.classList.add("dc-dragging"); });
      item.addEventListener("dragend", function () { item.classList.remove("dc-dragging"); });
      item.addEventListener("dragover", function (event) { if (dragged !== null) event.preventDefault(); });
      item.addEventListener("drop", function (event) {
        if (dragged === null || dragged === index) return;
        event.preventDefault();
        event.stopPropagation();
        photos.splice(index, 0, photos.splice(dragged, 1)[0]);
        drawPhotos();
        note(null, "photo_order", photos.map(function (each) { return each.id; }));
      });
      item.append(image, caption, remove);
      return item;
    }));
  }

  function photoAnswer(answer) {
    return answer.json().then(function (body) {
      if (!answer.ok) {
        say(body.message || "That did not work. Try again.", false);
        return;
      }
      say("", false);
      taken(answer, body);
      setStatus("Draft · saved " + body.saved_at);
    });
  }

  function addPhoto(file) {
    if (!file) return;
    afterSave(function () {
      var form = new FormData();
      form.append("photo", file);
      setStatus("Adding the photo…");
      return post(data.urls.photos, form, true).then(photoAnswer).catch(function () {
        say("The photo could not be sent. Check the connection and try again.", false);
      });
    });
  }

  function removePhoto(id) {
    afterSave(function () {
      return post(data.urls.photo_remove.replace("/0/remove/", "/" + id + "/remove/"), {}).then(photoAnswer).catch(function () {
        say("The photo could not be removed. Try again.", false);
      });
    });
  }

  function wirePhotos() {
    var input = document.getElementById("dc-photo-input");
    var drop = document.getElementById("dc-drop");
    input.addEventListener("change", function () {
      addPhoto(input.files[0]);
      input.value = "";
    });
    drop.addEventListener("dragover", function (event) { event.preventDefault(); drop.classList.add("dc-drop-on"); });
    drop.addEventListener("dragleave", function () { drop.classList.remove("dc-drop-on"); });
    drop.addEventListener("drop", function (event) {
      event.preventDefault();
      drop.classList.remove("dc-drop-on");
      if (event.dataTransfer.files.length) addPhoto(event.dataTransfer.files[0]);
    });
    drawPhotos();
  }

  /* ---------- card size ---------- */

  function currentScale() {
    var choice = document.getElementById("dc-zoom").value;
    var byWidth = (stage.clientWidth - 34) / CARD_WIDTH;
    if (choice === "page") {
      return Math.max(0.4, Math.min(1, byWidth, (window.innerHeight - stage.getBoundingClientRect().top - 60) / CARD_HEIGHT));
    }
    if (choice !== "fit") return Number(choice);
    return Math.max(0.4, Math.min(1, byWidth));
  }

  function resize() {
    var scale = currentScale();
    sheet.style.width = Math.round(CARD_WIDTH * scale) + "px";
    sheet.style.height = Math.round(CARD_HEIGHT * scale) + "px";
    frame.style.transform = "scale(" + scale + ")";
  }

  /* ---------- project settings ---------- */

  function closeSettings() {
    document.getElementById("dc-drawer").hidden = true;
    document.getElementById("dc-shade").hidden = true;
  }

  /* Opens Project settings; with a section name ("deliverables", "work", "beneficiaries", "project", "logo",
   * "places", "wording") it scrolls to that part, marks it and puts the cursor in its first control. */
  function showSection(body, section) {
    var part = section && body.querySelector('[data-section="' + section + '"]');
    if (!part) return;
    part.scrollIntoView({ block: "start" });
    part.classList.add("dc-set-here");
    window.setTimeout(function () { part.classList.remove("dc-set-here"); }, 2500);
    var first = part.querySelector("input:not([type=file]):not([hidden]), select, button");
    if (first) first.focus({ preventScroll: true });
  }

  function openSettings(section) {
    var drawer = document.getElementById("dc-drawer");
    var body = document.getElementById("dc-drawer-body");
    section = typeof section === "string" ? section : "";
    drawer.hidden = false;
    document.getElementById("dc-shade").hidden = false;
    document.getElementById("dc-settings-close").focus();
    body.textContent = "Loading…";
    fetch(data.urls.settings, { credentials: "same-origin" })
      .then(function (answer) {
        if (!answer.ok) throw new Error("settings");
        return answer.text();
      })
      .then(function (html) {
        var panel = new DOMParser().parseFromString(html, "text/html").body;
        body.replaceChildren.apply(body, Array.prototype.slice.call(panel.childNodes));
        settingsSlums = window.donorSlumPicker(document.getElementById("dc-slums"));
        showSection(body, section);
      })
      .catch(function () { body.textContent = "The settings could not be loaded. Close this and try again."; });
  }

  function settingsPayload(panel) {
    var payload = { names: {}, wording: {}, targets: {} };
    ["parameter", "indicator"].forEach(function (kind) {
      payload[kind + "s"] = Array.prototype.map.call(
        panel.querySelectorAll('input[data-choice="' + kind + '"]:checked'), function (box) { return Number(box.value); });
    });
    panel.querySelectorAll("[data-name]").forEach(function (field) { payload.names[field.dataset.name] = field.value; });
    panel.querySelectorAll("[data-wording]").forEach(function (field) { payload.wording[field.dataset.wording] = field.value; });
    panel.querySelectorAll("[data-target]").forEach(function (field) {
      payload.targets[field.dataset.target] = { target_value: field.value };
    });
    panel.querySelectorAll("[data-unit]").forEach(function (field) {
      payload.targets[field.dataset.unit] = Object.assign(payload.targets[field.dataset.unit] || {}, { unit: field.value });
    });
    payload.period = { start: document.getElementById("dc-period-start").value, end: document.getElementById("dc-period-end").value };
    payload.locations = settingsSlums ? settingsSlums.ids() : [];
    payload.remove_deliverables = Array.prototype.map.call(
      panel.querySelectorAll(".dc-removed[data-row]"), function (row) { return Number(row.dataset.row); });
    payload.new_deliverables = Array.prototype.map.call(panel.querySelectorAll("[data-new-deliverable]"), function (block) {
      return {
        id: Number(block.dataset.newDeliverable),
        target_value: block.querySelector("[data-new-target]").value,
        unit: block.querySelector("[data-new-unit]").value
      };
    });
    return payload;
  }

  function saveSettings(panel) {
    var problems = document.getElementById("dc-settings-problems");
    var state = document.getElementById("dc-settings-state");
    var most = panel.querySelector('[data-list="indicator"]');
    if (most && panel.querySelectorAll('input[data-choice="indicator"]:checked').length > Number(most.dataset.most)) {
      problems.textContent = "The card shows at most " + most.dataset.most + " beneficiary indicators. Switch one off.";
      problems.hidden = false;
      return;
    }
    state.textContent = "Saving…";
    afterSave(function () {
      return post(data.urls.settings, settingsPayload(panel))
        .then(function (answer) {
          if (!answer.ok) throw new Error("settings");
          return answer.json();
        })
        .then(function (body) {
          var keys = Object.keys(body.problems);
          if (!keys.length) {
            window.location.reload();
            return;
          }
          state.textContent = "";
          problems.textContent = "Some settings were not saved: " + keys.map(function (key) {
            return key.replace(/^(names|wording|targets)\./, "") + " — " + body.problems[key];
          }).join("  ");
          problems.hidden = false;
        })
        .catch(function () { state.textContent = "The settings could not be saved. Try again."; });
    }, function () { state.textContent = ""; });
  }

  function uploadLogo(input) {
    var form = new FormData();
    var state = document.getElementById("dc-settings-state");
    form.append("logo", input.files[0]);
    input.value = "";
    state.textContent = "Uploading the logo…";
    post(data.urls.settings, form, true)
      .then(function (answer) { return answer.json().then(function (body) { return { ok: answer.ok, body: body }; }); })
      .then(function (result) {
        if (!result.ok) {
          state.textContent = result.body.message || "The logo could not be saved.";
          return;
        }
        var image = document.getElementById("dc-logo");
        image.src = result.body.logo + "?t=" + Date.now();
        image.hidden = false;
        document.getElementById("dc-logo-none").hidden = true;
        state.textContent = "Logo saved. It shows on the card after you save settings or reload.";
      })
      .catch(function () { state.textContent = "The logo could not be sent. Try again."; });
  }

  function labelled(text, field, className) {
    var label = document.createElement("label");
    if (className) label.className = className;
    label.textContent = text;
    label.appendChild(field);
    return label;
  }

  function textField(attribute, value, limit, placeholder) {
    var field = document.createElement("input");
    field.type = "text";
    field.maxLength = limit;
    field.setAttribute(attribute, value);
    if (placeholder) field.placeholder = placeholder;
    return field;
  }

  /* A deliverable picked or created in the panel: its details open at once, and it joins the project on Save. */
  function addDeliverableBlock(item) {
    var block = document.createElement("div");
    var iconCell = document.createElement("div");
    var fields = document.createElement("div");
    var name = document.createElement("b");
    var row = document.createElement("div");
    var drop = document.createElement("button");
    var target = textField("data-new-target", "", 7);
    block.className = "dc-deliverable";
    block.dataset.newDeliverable = item.id;
    iconCell.className = "dc-icon-cell";
    if (item.icon) {
      var image = document.createElement("img");
      image.src = item.icon;
      image.alt = "";
      iconCell.appendChild(image);
    }
    fields.className = "dc-deliverable-fields";
    name.textContent = item.name;
    row.className = "dc-set-row";
    target.inputMode = "numeric";
    row.append(
      labelled("Name on the card", textField("data-name", "deliverable:" + item.id, 80, "Same name")),
      labelled("Target", target, "dc-small"),
      labelled("Unit", textField("data-new-unit", "", 100), "dc-small"));
    drop.type = "button";
    drop.className = "dc-link";
    drop.textContent = "Do not add after all";
    drop.addEventListener("click", function () {
      var option = document.createElement("option");
      option.value = item.id;
      option.textContent = item.name;
      option.dataset.icon = item.icon || "";
      document.getElementById("dc-add-deliverable").appendChild(option);
      block.remove();
    });
    fields.append(name, row, drop);
    block.append(iconCell, fields);
    var addRow = document.getElementById("dc-add-deliverable-row");
    addRow.parentNode.insertBefore(block, addRow);
    target.focus();
  }

  /* A parameter or indicator created in the panel joins its list, switched on, without reloading the panel. */
  function addChoiceRow(kind, item) {
    var list = document.querySelector('.dc-order[data-list="' + kind + '"]');
    var row = document.createElement("li");
    var toggle = document.createElement("label");
    var box = document.createElement("input");
    var knob = document.createElement("span");
    var nameCell = document.createElement("div");
    var name = document.createElement("b");
    toggle.className = "dc-toggle";
    box.type = "checkbox";
    box.dataset.choice = kind;
    box.value = item.id;
    box.checked = kind === "parameter" || list.querySelectorAll("input:checked").length < Number(list.dataset.most || 99);
    toggle.append(box, knob);
    nameCell.className = "dc-order-name";
    name.textContent = item.name;
    nameCell.append(name, textField("data-name", kind + ":" + item.id, 80, "Another name on the card (optional)"));
    row.append(toggle, nameCell);
    ["up", "down"].forEach(function (way) {
      var move = document.createElement("button");
      move.type = "button";
      move.className = "dc-move";
      move.dataset.move = way;
      move.textContent = way === "up" ? "↑" : "↓";
      move.setAttribute("aria-label", "Move " + item.name + " " + way);
      row.appendChild(move);
    });
    list.querySelectorAll("li.dc-empty").forEach(function (empty) { empty.remove(); });
    list.appendChild(row);
  }

  function createMaster(box) {
    var panel = document.getElementById("dc-settings");
    var line = box.querySelector("[data-new-problem]");
    var form = new FormData();
    box.querySelectorAll("[data-new-field]").forEach(function (field) {
      if (field.type === "file") {
        if (field.files.length) form.append(field.dataset.newField, field.files[0]);
      } else {
        form.append(field.dataset.newField, field.value);
      }
    });
    line.hidden = true;
    post(panel.dataset.masterUrl.replace("KIND", box.dataset.new), form, true)
      .then(function (answer) { return answer.json().then(function (body) { return { ok: answer.ok, body: body }; }); })
      .then(function (result) {
        if (result.ok) {
          if (box.dataset.new === "deliverable") addDeliverableBlock(result.body);
          else addChoiceRow(box.dataset.new, result.body);
          box.querySelectorAll("[data-new-field]").forEach(function (field) { field.value = ""; });
          box.open = false;
          return;
        }
        var problems = result.body.problems || {};
        line.textContent = result.body.message || Object.keys(problems).map(function (key) { return problems[key]; }).join(" ");
        line.hidden = false;
      })
      .catch(function () {
        line.textContent = "That could not be saved. Try again.";
        line.hidden = false;
      });
  }

  function changeIcon(input) {
    var panel = document.getElementById("dc-settings");
    var state = document.getElementById("dc-settings-state");
    var form = new FormData();
    var cell = input.closest(".dc-icon-cell, .dc-order-name");
    form.append("icon", input.files[0]);
    input.value = "";
    state.textContent = "Saving the icon…";
    post(panel.dataset.iconUrl.replace("KIND", input.dataset.iconKind).replace("ID", input.dataset.iconId), form, true)
      .then(function (answer) { return answer.json().then(function (body) { return { ok: answer.ok, body: body }; }); })
      .then(function (result) {
        if (!result.ok) {
          state.textContent = result.body.message || "The icon could not be saved.";
          return;
        }
        var image = cell.querySelector("img");
        if (image) {
          image.src = result.body.icon + "?t=" + Date.now();
          image.hidden = false;
        }
        state.textContent = "Icon saved. It shows on the card after you save settings or reload.";
      })
      .catch(function () { state.textContent = "The icon could not be sent. Try again."; });
  }

  function wireSettings() {
    var drawer = document.getElementById("dc-drawer");
    document.getElementById("dc-settings-open").addEventListener("click", function () { openSettings(); });
    document.getElementById("dc-settings-close").addEventListener("click", closeSettings);
    document.getElementById("dc-shade").addEventListener("click", closeSettings);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !drawer.hidden) closeSettings();
    });
    drawer.addEventListener("click", function (event) {
      var move = event.target.closest("[data-move]");
      if (move) {
        var row = move.closest("li");
        var other = move.dataset.move === "up" ? row.previousElementSibling : row.nextElementSibling;
        if (other) row.parentNode.insertBefore(row, move.dataset.move === "up" ? other : other.nextSibling);
        return;
      }
      if (event.target.dataset && event.target.dataset.removeDeliverable) {
        var removed = event.target.closest(".dc-deliverable").classList.toggle("dc-removed");
        event.target.textContent = removed ? "Will be removed when you save — keep it instead" : "Remove from this project";
        return;
      }
      if (event.target.hasAttribute && event.target.hasAttribute("data-new-create")) {
        createMaster(event.target.closest("[data-new]"));
        return;
      }
      if (event.target.id === "dc-settings-save") saveSettings(document.getElementById("dc-settings"));
    });
    drawer.addEventListener("change", function (event) {
      if (event.target.id === "dc-add-deliverable" && event.target.value) {
        var chosen = event.target.selectedOptions[0];
        addDeliverableBlock({ id: Number(chosen.value), name: chosen.textContent, icon: chosen.dataset.icon });
        chosen.remove();
        event.target.value = "";
        return;
      }
      if (event.target.id === "dc-logo-input" && event.target.files.length) uploadLogo(event.target);
      else if (event.target.dataset && event.target.dataset.iconKind && event.target.files.length) changeIcon(event.target);
    });
  }

  /* ---------- PDF ---------- */

  function checkPdf() {
    var tab = window.open("", "_blank");
    afterSave(function () {
      setStatus("Making the PDF…");
      return post(data.urls.check_pdf, {})
        .then(function (answer) { return answer.json().then(function (body) { return { ok: answer.ok, body: body }; }); })
        .then(function (result) {
          setStatus("Draft");
          if (!result.ok) {
            if (tab) tab.close();
            say(result.body.message || "The PDF could not be made.", false);
            return;
          }
          say("", false);
          if (tab) tab.location = result.body.url;
          else window.location = result.body.url;
        })
        .catch(function () {
          if (tab) tab.close();
          setStatus("Draft");
          say("The PDF could not be made. Check the connection and try again.", false);
        });
    }, function () { if (tab) tab.close(); });
  }

  /* ---------- finishing and versions ---------- */

  function openBox(box) {
    box.open = true;
    box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function showFinishProblems(problems) {
    var list = document.getElementById("dc-finish-problems");
    list.replaceChildren.apply(list, problems.map(function (problem) {
      var item = document.createElement("li");
      item.textContent = problem.message + " ";
      if (problem.open === "settings" || problem.open === "photos") {
        var go = document.createElement("button");
        go.type = "button";
        go.className = "dc-link";
        go.textContent = problem.open === "settings" ? "Open project settings" : "Open photos";
        go.addEventListener("click", function () {
          if (problem.open === "settings") openSettings(/logo/.test(problem.message) ? "logo" : "deliverables");
          else openBox(document.getElementById("dc-photos").closest("details"));
        });
        item.appendChild(go);
      }
      return item;
    }));
  }

  function finishMonth() {
    var state = document.getElementById("dc-finish-state");
    var go = document.getElementById("dc-finish-go");
    go.disabled = true;
    state.textContent = "Saving, then making the PDF…";
    afterSave(function () {
      return post(data.urls.finish, { note: document.getElementById("dc-finish-note").value, fits: window.donorCardFits === true })
        .then(function (answer) { return answer.json().then(function (body) { return { status: answer.status, body: body }; }); })
        .then(function (result) {
          if (result.status === 200) {
            changes = {};
            window.location.hash = "versions";
            window.location.reload();
            return;
          }
          go.disabled = false;
          state.textContent = result.status === 400 ? "Not finished yet:" : (result.body.message || "That did not work.");
          showFinishProblems(result.body.problems || []);
        })
        .catch(function () {
          go.disabled = false;
          state.textContent = "The month could not be finished. Check the connection and try again.";
        });
    }, function () {
      go.disabled = false;
      state.textContent = "";
    });
  }

  function copyVersion(button) {
    var sure = window.confirm("Copy v" + button.dataset.number + " into the draft? The numbers, remarks, captions and layout in the draft now are replaced.");
    if (!sure) return;
    afterSave(function () {
      return post(button.dataset.copy, {})
        .then(function (answer) {
          if (!answer.ok) throw new Error("copy");
          changes = {};
          window.location.reload();
        })
        .catch(function () { say("The version could not be copied. Try again.", false); });
    });
  }

  function wireFinish() {
    var panel = document.getElementById("dc-finish");
    document.getElementById("dc-finish-open").addEventListener("click", function () {
      panel.hidden = false;
      document.getElementById("dc-finish-state").textContent = "";
      showFinishProblems([]);
      document.getElementById("dc-finish-note").focus();
    });
    document.getElementById("dc-finish-cancel").addEventListener("click", function () { panel.hidden = true; });
    document.getElementById("dc-finish-go").addEventListener("click", finishMonth);
    document.getElementById("dc-versions").addEventListener("click", function (event) {
      if (event.target.dataset && event.target.dataset.copy) copyVersion(event.target);
    });
    if (window.location.hash === "#versions") openBox(document.getElementById("dc-versions"));
  }

  /* ---------- start ---------- */

  document.getElementById("dc-switch").addEventListener("click", function (event) {
    var show = event.target.dataset && event.target.dataset.show;
    if (!show) return;
    document.getElementById("dc-columns").dataset.show = show;
    this.querySelectorAll(".dc-tab").forEach(function (tab) { tab.classList.toggle("dc-tab-on", tab === event.target); });
    resize();
    measure();
  });
  document.getElementById("dc-zoom").addEventListener("change", resize);
  document.getElementById("dc-reload").addEventListener("click", function () { window.location.reload(); });
  document.getElementById("dc-check-pdf").addEventListener("click", checkPdf);
  window.addEventListener("resize", resize);
  window.addEventListener("beforeunload", function (event) {
    if (Object.keys(changes).length && !stopped) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  wireFields();
  wirePhotos();
  wireSettings();
  wireFinish();
  resize();

  window.donorCard = {
    page: page,
    frameDocument: frameDocument,
    note: note,
    currentScale: currentScale,
    measure: measure,
    layout: data.layout,
    setMode: function (name) { mode = name; },
    hold: function (flag) {
      held = flag;
      if (!flag && waitingCard) drawCard(waitingCard);
    },
    photos: function () { return photos; }
  };

  frame.addEventListener("load", wireFrame, { once: true });
  frame.srcdoc = data.card_html;
})();
