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
  var PIXELS = 96;  // CSS px in one inch
  var SPARE = 24;   // px kept free above the footer, a line of text: the PDF engine's fonts can wrap one line more
  var pagePercent = data.page_sizes[0];  // the page's size in % of A4, both ways
  var cardFits = null;  // null until the card has been measured
  var saveFailure = "";  // why the last save did not go through, when the server said so
  var SAVE_AFTER = 900;
  var RETRY_AFTER = 5000;
  var FRAME_STYLE =
    "html{background:transparent}body{margin:0}" +
    "[data-field]{cursor:text;border-radius:3px}" +
    "[data-field]:hover{outline:1px dashed #3d6a96;outline-offset:3px}" +
    ".photo-caption [data-field]{display:block;min-height:13px}" +
    // inline like in the PDF, or its lines are measured lower than they are printed
    "[data-field=remarks]:empty{display:inline-block;min-width:240px;min-height:1.2em}" +
    ".dc-focus{outline:2px solid #3d6a96 !important;outline-offset:4px}" +
    "[data-field][contenteditable]:empty{display:inline-block;min-width:1em;min-height:1em}" +
    "[data-field][contenteditable]:focus{outline:2px solid #e8b923 !important;outline-offset:4px;background:#fffbe8}";

  var seen = data.seen;
  var drawn = data.drawn;  // the server's mark of the card on screen; Finish sends it back
  var refusedFields = {};  // {field: why}: typed values the server did not take, until they are typed again
  var mayBeEmpty = data.may_be_empty || [];  // the boxes the records give no number for: they need none
  var DASH = "–";
  var token = "";  // a fresh security token, once the page's own was replaced by signing in again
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

  /* The month's state in the server's words, "Completed v1" or "Draft", with what just happened to it. */
  var monthState = data.state;
  function setState(state, extra) {
    monthState = state || monthState;
    setStatus(monthState + (extra ? " · " + extra : ""));
  }

  function failed(text) {
    var error = new Error(text);
    error.say = text;
    return error;
  }

  /* The server's JSON answer as {ok, status, body}. A page instead of JSON means signed out or a server error;
   * each fails with its own words in error.say. */
  function readAnswer(answer) {
    var isJson = (answer.headers.get("Content-Type") || "").indexOf("application/json") >= 0;
    if (isJson) return answer.json().then(function (body) { return { ok: answer.ok, status: answer.status, body: body }; });
    if (answer.redirected || answer.ok) {
      return Promise.reject(failed("You are signed out. Sign in again in another tab, then come back here and try again."));
    }
    if (answer.status === 403) return Promise.reject(failed("The server refused this. Your typing is still here: copy it, then reload the page."));
    var error = failed("The server had an error (" + answer.status + "). Reload the page to see what was saved.");
    error.server = true;
    return Promise.reject(error);
  }

  function why(error, otherwise) {
    return error && error.say ? error.say : otherwise;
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

  /* The characters of a text as the server counts them: an emoji is one. */
  function lengthOf(text) {
    return Array.from(text.trim()).length;
  }

  /* Why the server would refuse this value, said while it is typed. Nothing typed or pasted is ever cut. */
  function tooMuch(key, text) {
    var limits = data.limits;
    if (key === "remarks") {
      var lines = text.trim().split("\n").length;
      var letters = lengthOf(text);
      if (letters > limits.remarks) return "Remarks: at most " + limits.remarks + " characters. This has " + letters + ".";
      return lines > limits.lines ? "Remarks: at most " + limits.lines + " lines. This has " + lines + "." : "";
    }
    if (key.indexOf("caption:") === 0) {
      var length = lengthOf(text);
      return length > limits.caption ? "Photo caption: at most " + limits.caption + " characters. This has " + length + "." : "";
    }
    var plain = text.trim();
    if (!plain && mayBeEmpty.indexOf(key) >= 0) return "";
    if (/^[0-9]{1,3}(,[0-9]{2,3})+$/.test(plain)) plain = plain.replace(/,/g, "");
    return /^[0-9]+$/.test(plain) && Number(plain) <= limits.number ? "" : "Whole numbers only, from 0 to 999,999.";
  }

  function noteField(key, text) {
    if (key === "remarks") note(null, "remarks", text);
    else if (key.indexOf("caption:") === 0) note("captions", key.slice(8), text);
    else note("values", key, text);
  }

  function schedule() {
    if (stopped) return;
    setState("", "not saved yet");
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(save, SAVE_AFTER);
  }

  function inTurn(job) {
    queue = queue.then(job, job);
    return queue;
  }

  function sendOnce(url, body, isForm) {
    var headers = isForm ? {} : { "Content-Type": "application/json" };
    if (token) headers["X-CSRFToken"] = token;
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: isForm ? body : JSON.stringify(body)
    });
  }

  /* Signing in again in another tab replaces the security token this page was made with. A page of our own then gives
   * the new one, so what was typed here can still be saved. Resolves to false when there is none. */
  function freshToken() {
    return fetch("/reports/", { credentials: "same-origin" }).then(function (answer) {
      return answer.ok && !answer.redirected ? answer.text() : "";
    }).then(function (html) {
      var tag = html && new DOMParser().parseFromString(html, "text/html")
        .querySelector("script[data-token], input[name=csrfmiddlewaretoken]");
      var found = tag && (tag.getAttribute("data-token") || tag.value);
      if (!found) return false;
      token = found;
      return true;
    }).catch(function () { return false; });
  }

  function post(url, body, isForm) {
    return sendOnce(url, body, isForm).then(function (answer) {
      var isJson = (answer.headers.get("Content-Type") || "").indexOf("application/json") >= 0;
      if (answer.status !== 403 || isJson) return answer;
      return freshToken().then(function (found) { return found ? sendOnce(url, body, isForm) : answer; });
    });
  }

  function photoIds(list) {
    return list.map(function (photo) { return photo.id; }).join(",");
  }

  // The photo boxes are rebuilt only when a photo was added, removed or moved: rebuilding them on every
  // save would take the cursor out of a caption being typed.
  function taken(answer, body) {
    seen = body.seen;
    drawn = body.drawn;
    drawCheck(body.check_html || "");
    mayBeEmpty = body.may_be_empty || [];
    drawGaps(body.gaps || {}, body.missing || []);
    drawLate(body.late || {});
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
        .then(readAnswer)
        .then(function (result) {
          if (result.status === 409) {
            stopped = true;
            setStatus("Not saved");
            say(result.body.message, true);
            return;
          }
          if (!result.ok) throw new Error("save " + result.status);
          taken(result, result.body);
          keepProblems(sending, result.body.problems || {});
          showProblems(refusedFields);
          document.getElementById("dc-finished").hidden = true;
          saveFailure = "";
          say("", false);
          setState(result.body.state, Object.keys(changes).length ? "not saved yet" : "saved " + result.body.saved_at);
        })
        .catch(function (error) {
          changes = merge(changes, sending);
          saveFailure = error && error.server
            ? "The server had an error, so your last changes are not saved yet. This page keeps trying."
            : (error && error.say) || "";
          if (saveFailure) say(saveFailure, false);
          setStatus("Not saved yet — trying again");
          window.clearTimeout(saveTimer);
          saveTimer = window.setTimeout(save, RETRY_AFTER);
        });
    });
  }

  /* Runs the job once everything typed is saved. If a save failed, or the month was changed by someone
   * else, the job is not run: finishing or sending a PDF would otherwise leave the last edits out. `blocked` gets
   * the reason, to show it where the person is looking. */
  function afterSave(job, blocked) {
    save();
    return inTurn(function () {
      if (stopped || Object.keys(changes).length) {
        var reason = stopped
          ? "This month was changed by someone else, so this was not done. Reload the page, then try again."
          : saveFailure || "Your last changes are not saved yet, so this was not done. Try again once the page says saved.";
        say(reason, stopped);
        if (blocked) blocked(reason);
        return null;
      }
      return job();
    });
  }

  /* A refused value stays marked until its own box is typed in again, not only until the next save. */
  function keepProblems(sent, problems) {
    Object.keys(sent.values || {}).forEach(function (key) { delete refusedFields[key]; });
    Object.keys(sent.captions || {}).forEach(function (key) { delete refusedFields["caption:" + key]; });
    if ("remarks" in sent) delete refusedFields.remarks;
    Object.assign(refusedFields, problems);
  }

  function showProblems(problems) {
    page.querySelectorAll(".dc-fields .dc-bad").forEach(function (field) {
      field.classList.remove("dc-bad");
      field.removeAttribute("aria-invalid");
      field.title = "";
    });
    page.querySelectorAll(".dc-fields .dc-problem:not([data-check-problem])").forEach(function (line) { line.remove(); });
    page.querySelectorAll(".dc-fields [aria-describedby^='dc-why-']").forEach(function (field) { field.removeAttribute("aria-describedby"); });
    Object.keys(problems).forEach(function (key) {
      var field = leftField(key);
      if (!field) return;
      var line = document.createElement("p");
      line.className = "dc-problem";
      line.id = "dc-why-" + key.replace(":", "-");
      line.setAttribute("role", "alert");
      line.textContent = problems[key];
      field.setAttribute("aria-describedby", line.id);
      field.classList.add("dc-bad");
      field.setAttribute("aria-invalid", "true");
      field.title = problems[key];
      (field.closest(".dc-row, td, .dc-photo, .dc-slum-cells label, .dc-box-body") || field.parentNode).appendChild(line);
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

  function setPage(box, percent) {
    var width = data.a4[0] * percent / 100 + "in";
    box.style.width = width;
    box.style.height = data.a4[1] * percent / 100 + "in";
    frameDocument().body.style.width = width;
  }

  /* The free space above the footer, in px; negative when the card is too long for the page. */
  function spare(box) {
    var footer = box.querySelector(".footer");
    var limit = footer ? footer.getBoundingClientRect().top : box.getBoundingClientRect().bottom;
    var bottom = 0;
    Array.prototype.forEach.call(box.children, function (child) {
      if (child !== footer) bottom = Math.max(bottom, child.getBoundingClientRect().bottom);
    });
    return limit - bottom;
  }

  /* Finds the smallest page that holds the card: A4, then 1% larger in width and height at a time. */
  function measure() {
    var box = onCard(".container");
    if (!box) return;
    var smallest = data.page_sizes[0];
    var largest = data.page_sizes[1];
    var percent = smallest;
    for (; percent <= largest; percent += 1) {
      setPage(box, percent);
      if (spare(box) >= SPARE) break;
    }
    cardFits = percent <= largest || spare(box) >= 0;
    pagePercent = Math.min(percent, largest);
    resize();
    if (!cardFits) {
      fitLine.textContent = "The card is longer than one page, even at its largest size. Shorten the remarks or show fewer rows, cards or photos.";
    } else if (pagePercent === 100) {
      fitLine.textContent = "Fits one A4 page.";
    } else {
      fitLine.textContent = "Fits one page, " + (pagePercent - 100) + "% larger than A4. On paper, print it with “Fit to page”.";
    }
    fitLine.classList.toggle("dc-fit-long", !cardFits);
  }

  function editOnCard(target) {
    var key = target.dataset.field;
    try { target.contentEditable = "plaintext-only"; } catch (e) { target.contentEditable = "true"; }
    if (target.contentEditable !== "plaintext-only") target.contentEditable = "true";
    // The dash of a missing number is no text to type after
    if (isNumberField(key) && target.textContent.trim() === DASH) target.textContent = "";
    target.focus();
    var left = leftField(key);
    if (left) {
      reveal(left);
      left.classList.add("dc-linked");
    }
  }

  /* Opens the boxes a field sits in and scrolls to it. */
  function reveal(field) {
    var box = field.closest("details");
    while (box) {
      box.open = true;
      box = box.parentElement && box.parentElement.closest("details");
    }
    field.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function goToField(key) {
    var field = leftField(key);
    if (!field) return;
    reveal(field);
    field.focus({ preventScroll: true });
    if (field.select) field.select();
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
      if (isNumberField(key) && event.data && /[^0-9,]/.test(event.data)) event.preventDefault();
    });

    doc.addEventListener("paste", function (event) {
      var field = event.target.closest && event.target.closest("[data-field]");
      if (!field) return;
      event.preventDefault();
      var text = (event.clipboardData || window.clipboardData).getData("text");
      if (field.dataset.field !== "remarks") text = text.replace(/\s+/g, " ");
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
      if (isNumberField(field.dataset.field) && !field.textContent.trim() && mayBeEmpty.indexOf(field.dataset.field) >= 0) {
        field.textContent = DASH;
      }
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
      var count = document.getElementById("dc-remarks-count");
      var letters = lengthOf(field.value);
      count.textContent = letters + " of " + data.limits.remarks;
      count.classList.toggle("dc-over", letters > data.limits.remarks);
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
      var target = cardField(key);
      if (target) target.textContent = field.value;
      fieldTouched(field);
      noteField(key, field.value);
      // Said while typing; the server says the same when it saves
      var problem = tooMuch(key, field.value);
      if (problem) refusedFields[key] = problem;
      else delete refusedFields[key];
      showProblems(refusedFields);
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
      caption.placeholder = "Caption, e.g. Gholai Nagar — toilet";
      caption.value = photo.caption;
      caption.dataset.field = "caption:" + photo.id;
      caption.setAttribute("aria-label", "Caption for photo " + (index + 1));
      caption.addEventListener("input", function () { photo.caption = caption.value; });
      remove.type = "button";
      remove.className = "dc-link";
      remove.textContent = "Remove";
      remove.setAttribute("aria-label", "Remove photo " + (index + 1));
      remove.addEventListener("click", function () {
        if (!window.confirm("Remove photo " + (index + 1) + (photo.caption ? ", “" + photo.caption + "”" : "") + "?")) return;
        remove.disabled = true;
        removePhoto(photo.id, remove);
      });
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
    return readAnswer(answer).then(function (result) {
      if (!result.ok) {
        stopped = stopped || result.status === 409;
        say(result.body.message || "That did not work. Try again.", stopped);
        setState("");
        return false;
      }
      say("", false);
      taken(result, result.body);
      document.getElementById("dc-finished").hidden = true;
      setState(result.body.state, "saved " + result.body.saved_at);
      return true;
    });
  }

  /* One after the other, so each lands on the card it was added to. */
  function addPhotos(files) {
    var room = data.photo_slots - photos.length;
    var chosen = Array.prototype.slice.call(files);
    chosen.slice(0, room).forEach(addPhoto);
    if (chosen.length > room) {
      inTurn(function () {
        say(room > 0 ? "The card shows " + data.photo_slots + " photos, so only the first " + room + " you picked " +
          (room === 1 ? "was" : "were") + " added." : "The card shows " + data.photo_slots + " photos. Remove one first.", false);
      });
    }
  }

  function addPhoto(file) {
    if (!file) return;
    afterSave(function () {
      var form = new FormData();
      form.append("photo", file);
      form.append("seen", seen);
      setStatus("Adding the photo…");
      return post(data.urls.photos, form, true).then(photoAnswer).catch(function (error) {
        say(why(error, "The photo could not be sent. Check the connection and try again."), false);
        setState("");
      });
    });
  }

  function removePhoto(id, button) {
    afterSave(function () {
      return post(data.urls.photo_remove.replace("/0/remove/", "/" + id + "/remove/"), { seen: seen }).then(photoAnswer)
        .then(function (done) { button.disabled = Boolean(done); })
        .catch(function (error) {
          button.disabled = false;
          say(why(error, "The photo could not be removed. Try again."), false);
        });
    }, function () { button.disabled = false; });
  }

  function wirePhotos() {
    var input = document.getElementById("dc-photo-input");
    var drop = document.getElementById("dc-drop");
    input.addEventListener("change", function () {
      addPhotos(input.files);
      input.value = "";
    });
    drop.addEventListener("dragover", function (event) { event.preventDefault(); drop.classList.add("dc-drop-on"); });
    drop.addEventListener("dragleave", function () { drop.classList.remove("dc-drop-on"); });
    drop.addEventListener("drop", function (event) {
      event.preventDefault();
      drop.classList.remove("dc-drop-on");
      if (event.dataTransfer.files.length) addPhotos(event.dataTransfer.files);
    });
    drawPhotos();
  }

  /* ---------- card size ---------- */

  function cardWidth() { return Math.round(data.a4[0] * PIXELS * pagePercent / 100); }
  function cardHeight() { return Math.ceil(data.a4[1] * PIXELS * pagePercent / 100); }

  function currentScale() {
    var choice = document.getElementById("dc-zoom").value;
    var byWidth = (stage.clientWidth - 34) / cardWidth();
    if (choice === "page") {
      return Math.max(0.4, Math.min(1, byWidth, (window.innerHeight - stage.getBoundingClientRect().top - 60) / cardHeight()));
    }
    if (choice !== "fit") return Number(choice);
    return Math.max(0.4, Math.min(1, byWidth));
  }

  function resize() {
    var scale = currentScale();
    frame.style.width = cardWidth() + "px";
    frame.style.height = cardHeight() + "px";
    sheet.style.width = Math.round(cardWidth() * scale) + "px";
    sheet.style.height = Math.round(cardHeight() * scale) + "px";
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
          problems.textContent = "Some settings were not saved. " + keys.map(function (key) {
            return body.problems[key];
          }).join(" ");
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

  function textField(attribute, value, placeholder) {
    var field = document.createElement("input");
    field.type = "text";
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
    var target = textField("data-new-target", "");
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
      labelled("Name on the card", textField("data-name", "deliverable:" + item.id, "Same name")),
      labelled("Target", target, "dc-small"),
      labelled("Unit", textField("data-new-unit", ""), "dc-small"));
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
    nameCell.append(name, textField("data-name", kind + ":" + item.id, "Another name on the card (optional)"));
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
    measure();
    if (cardFits === false) {
      say(fitLine.textContent, false);
      return;
    }
    var tab = window.open("", "_blank");
    afterSave(function () {
      setStatus("Making the PDF…");
      measure();
      return post(data.urls.check_pdf, { page: cardFits ? pagePercent : null })
        .then(readAnswer)
        .then(function (result) {
          setState("");
          if (!result.ok) {
            if (tab) tab.close();
            say(result.body.message || "The PDF could not be made.", false);
            return;
          }
          say("", false);
          if (tab) tab.location = result.body.url;
          else window.location = result.body.url;
        })
        .catch(function (error) {
          if (tab) tab.close();
          setState("");
          say(why(error, "The PDF could not be made. Check the connection and try again."), false);
        });
    }, function () { if (tab) tab.close(); });
  }

  /* ---------- finishing and versions ---------- */

  function openBox(box) {
    box.open = true;
    box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function finishState(text) {
    document.getElementById("dc-finish-state").textContent = text;
  }

  var FIXED_AT = { settings: "Open project settings", photos: "Open photos", check: "Go to the line", field: "Go to the number" };

  function goTo(problem) {
    if (problem.open === "settings") openSettings(problem.part || (/logo/.test(problem.message) ? "logo" : "deliverables"));
    else if (problem.open === "photos") openBox(document.getElementById("dc-photos").closest("details"));
    else if (problem.open === "field") goToField(problem.field);
    else goToLine(problem.line);
  }

  function refusedProblems() {
    return Object.keys(refusedFields).map(function (key) {
      return { message: refusedFields[key] + " The card still has the older value.", open: "field", field: key };
    });
  }

  function showFinishProblems(problems) {
    listInto(document.getElementById("dc-finish-problems"), problems);
  }

  function listInto(list, problems) {
    list.replaceChildren.apply(list, problems.map(function (problem) {
      var item = document.createElement("li");
      item.textContent = problem.message + " ";
      if (FIXED_AT[problem.open]) {
        var go = document.createElement("button");
        go.type = "button";
        go.className = "dc-link";
        go.textContent = FIXED_AT[problem.open];
        go.addEventListener("click", function () { goTo(problem); });
        item.appendChild(go);
      }
      return item;
    }));
  }

  /* Missing numbers do not stop anyone: they are listed, so nobody finishes without knowing. */
  function showFinishWarnings(warnings) {
    var box = document.getElementById("dc-finish-warnings");
    box.hidden = !warnings.length;
    document.getElementById("dc-finish-warnings-title").textContent =
      warnings.length === 1 ? "1 line is not complete. You can still finish." : warnings.length + " lines are not complete. You can still finish.";
    listInto(document.getElementById("dc-finish-warnings-list"), warnings);
  }

  /* Opening the box asks the server what is left, so nobody has to press the last button to find out. */
  function openFinish() {
    var go = document.getElementById("dc-finish-go");
    document.getElementById("dc-finish").hidden = false;
    document.getElementById("dc-finish-note").focus();
    showFinishProblems([]);
    showFinishWarnings([]);
    finishState("Looking at what is left…");
    go.disabled = true;
    afterSave(function () {
      return fetch(data.urls.ready, { credentials: "same-origin" }).then(readAnswer).then(function (result) {
        var problems = refusedProblems().concat(result.body.problems || []);
        measure();
        if (cardFits === null) problems.push({ message: "The card has not loaded. Reload the page.", open: "card" });
        else if (!cardFits) problems.push({ message: "The card is longer than one page.", open: "card" });
        showFinishProblems(problems);
        showFinishWarnings(result.body.warnings || []);
        finishState(problems.length ? "Not ready yet. What is left is listed above." : "Ready to finish.");
        go.disabled = problems.length > 0;
      });
    }, function (reason) {
      finishState(reason);
      go.disabled = false;
    }).catch(function (error) {
      finishState(why(error, "What is left could not be read. You can still try to finish."));
      go.disabled = false;
    });
  }

  function finishMonth() {
    var go = document.getElementById("dc-finish-go");
    var attach = document.getElementById("dc-finish-attach");
    if (go.disabled) return;
    go.disabled = true;
    finishState("Saving, then making the PDF. This can take a minute…");
    afterSave(function () {
      var refusals = refusedProblems();
      if (refusals.length) {
        go.disabled = false;
        showFinishProblems(refusals);
        finishState("Not finished yet. What is left is listed above.");
        return null;
      }
      measure();
      return post(data.urls.finish, {
        drawn: drawn,
        note: document.getElementById("dc-finish-note").value,
        page: cardFits ? pagePercent : null,
        attach: Boolean(attach && attach.checked)
      })
        .then(readAnswer)
        .then(function (result) {
          if (result.ok) {
            changes = {};
            setState(result.body.state);
            finishState(result.body.message);
            window.location.hash = "finished-" + result.body.version;
            window.location.reload();
            return;
          }
          go.disabled = false;
          finishState(result.status === 400 && result.body.problems ? "Not finished yet. What is left is listed above."
            : (result.body.message || "That did not work."));
          if (result.status === 409) say(result.body.message, true);
          showFinishProblems(result.body.problems || []);
        })
        .catch(function (error) {
          go.disabled = false;
          finishState(why(error, "The server did not answer. The month may be finished already: reload the page to see."));
        });
    }, function (reason) {
      go.disabled = false;
      finishState(reason);
    });
  }

  /* After finishing, the page is loaded again with #finished-<version>: say so, with its PDF beside it. */
  function sayFinished() {
    var found = /^#finished-([0-9]+)$/.exec(window.location.hash);
    var row = found && document.querySelector('.dc-version[data-number="' + found[1] + '"]');
    if (!row) return;
    var box = document.getElementById("dc-finished");
    var link = document.getElementById("dc-finished-pdf");
    var hasPdf = row.dataset.pdf === "1";
    document.getElementById("dc-finished-text").textContent = data.month + " is finished as version " + found[1] + "." +
      (hasPdf ? "" : " Its PDF is not made yet, because the PDF service did not make it. The numbers are safe.");
    link.href = row.querySelector("[data-pdf-link]").href;
    link.textContent = hasPdf ? "Download PDF" : "Make the PDF now";
    box.hidden = false;
    openBox(document.getElementById("dc-versions"));
    box.scrollIntoView({ block: "nearest" });
    window.history.replaceState(null, "", "#versions");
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

  /* Attaches a finished version to the sponsor, or takes it off. */
  function attachVersion(button) {
    var on = button.dataset.on !== "1";
    button.disabled = true;
    post(button.dataset.attach, { on: on }).then(readAnswer).then(function (result) {
      if (!result.ok) throw failed(result.body.message || "That did not work. Try again.");
      window.location.hash = "versions";
      window.location.reload();
    }).catch(function (error) {
      button.disabled = false;
      say(why(error, "That could not be saved. Try again."), false);
    });
  }

  function wireFinish() {
    var panel = document.getElementById("dc-finish");
    document.getElementById("dc-finish-open").addEventListener("click", openFinish);
    document.getElementById("dc-finish-cancel").addEventListener("click", function () { panel.hidden = true; });
    document.getElementById("dc-finish-go").addEventListener("click", finishMonth);
    document.getElementById("dc-versions").addEventListener("click", function (event) {
      if (event.target.dataset && event.target.dataset.copy) copyVersion(event.target);
      if (event.target.dataset && event.target.dataset.attach) attachVersion(event.target);
    });
    if (window.location.hash === "#versions") openBox(document.getElementById("dc-versions"));
    sayFinished();
  }

  /* ---------- the data team's check ---------- */

  /* The server's redrawn check box after every save: which lines are ticked, differ or must be typed follows from the
   * numbers just saved. Reasons being typed, the open state and the cursor stay where they were. */
  function drawCheck(html) {
    var place = document.getElementById("dc-check-place");
    var old = document.getElementById("dc-check");
    var fresh = html && new DOMParser().parseFromString(html, "text/html").getElementById("dc-check");
    if (!fresh) { place.replaceChildren(); return; }
    var active = document.activeElement;
    var activeRow = old && active && old.contains(active) && active.closest("[data-line]");
    var inReason = activeRow && active.hasAttribute("data-check-reason");
    var typed = {};
    if (old) {
      fresh.open = old.open;
      old.querySelectorAll("[data-check-reason]").forEach(function (field) {
        typed[field.closest("[data-line]").dataset.line] = field.value;
      });
    }
    fresh.querySelectorAll("[data-check-reason]").forEach(function (field) {
      field.value = typed[field.closest("[data-line]").dataset.line] || "";
    });
    place.replaceChildren(document.importNode(fresh, true));
    // importNode copies the markup, not what is typed
    place.querySelectorAll("[data-check-reason]").forEach(function (field) {
      field.value = typed[field.closest("[data-line]").dataset.line] || "";
    });
    if (activeRow) {
      var row = checkLine(activeRow.dataset.line);
      var again = row && (inReason ? row.querySelector("[data-check-reason]") : row);
      if (again) again.focus({ preventScroll: true });
    }
  }

  /* The amber marks beside the boxes: what the records could not fill, or filled only partly, and why. */
  function drawGaps(gaps, missing) {
    page.querySelectorAll("[data-gap-for]").forEach(function (line) {
      var key = line.dataset.gapFor;
      var field = leftField(key);
      line.textContent = gaps[key] || "";
      line.hidden = !gaps[key];
      if (!field) return;
      field.classList.toggle("dc-gap", Boolean(gaps[key]));
      if (missing.indexOf(key) >= 0) field.placeholder = "missing";
      else field.removeAttribute("placeholder");
    });
  }

  /* The blue marks: numbers the records changed after the month's first reading, until the data team has seen them. */
  var lateNow = data.late || {};

  function drawLate(late) {
    var count = Object.keys(late).length;
    lateNow = late;
    page.querySelectorAll("[data-late-for]").forEach(function (note) {
      var key = note.dataset.lateFor;
      var field = leftField(key);
      var change = late[key];
      note.querySelector("[data-late-words]").textContent = change ? change.words : "";
      note.hidden = !change;
      if (field) field.classList.toggle("dc-late", Boolean(change));
    });
    var button = document.getElementById("dc-late-button-count");
    document.getElementById("dc-late-count").textContent = count;
    document.getElementById("dc-late-plural").textContent = count === 1 ? "" : "s";
    if (button) button.textContent = count;
    document.getElementById("dc-late-summary").hidden = !count;
  }

  /* Seen covers what this page shows: a reading that came after it was drawn stays marked. */
  function markSeen(field) {
    var upto = field ? (lateNow[field] || {}).upto : Math.max.apply(null, [0].concat(
      Object.keys(lateNow).map(function (key) { return lateNow[key].upto; })));
    return post(data.urls.seen, { field: field, upto: upto || 0 }).then(readAnswer).then(function (result) {
      if (!result.ok) throw failed(result.body.message || "This could not be marked as seen.");
      drawLate(result.body.late || {});
      setState(result.body.state);
    }).catch(function (error) { say(why(error, "This could not be marked as seen. Check the connection.")); });
  }

  function wireLate() {
    document.getElementById("dc-page").addEventListener("click", function (event) {
      var button = event.target.closest("[data-seen]");
      if (!button) return;
      button.disabled = true;
      markSeen(button.dataset.seen).then(function () { button.disabled = false; });
    });
  }

  function checkLine(line) {
    return document.querySelector('#dc-check [data-line="' + line + '"]');
  }

  function goToLine(line) {
    var box = document.getElementById("dc-check");
    var row = line && checkLine(line);
    if (!box) return;
    openBox(box);
    if (!row) return;
    row.scrollIntoView({ block: "center", behavior: "smooth" });
    row.focus({ preventScroll: true });
  }

  /* After a line is ticked the next one that still needs a tick is focused, so nobody has to look for it. */
  function goToNextLine() {
    var next = document.querySelector('#dc-check [data-check="tick"]');
    if (next) goToLine(next.closest("[data-line]").dataset.line);
    else goToLine("");
  }

  function sendCheck(row, what) {
    var line = row.dataset.line;
    var reason = row.querySelector("[data-check-reason]");
    var words = reason ? reason.value : "";
    var name = row.querySelector("b").textContent;
    row.querySelector("[data-check-problem]").hidden = true;
    row.querySelectorAll("[data-check]").forEach(function (button) { button.disabled = true; });
    afterSave(function () {
      return post(data.urls.check, { line: line, "do": what, reason: words, seen: seen })
        .then(readAnswer)
        .then(function (result) {
          stopped = stopped || result.status === 409;
          if (!result.ok) throw failed(result.body.message || "That did not work. Try again.");
          say("", false);
          takeNumbers(result.body.values || {});
          taken(result, result.body);
          setState(result.body.state, what === "tick" ? name + " checked" : "saved " + result.body.saved_at);
          if (what === "tick") goToNextLine();
          else goToLine(line);
        });
    }, function (text) { throw failed(text); }).catch(function (error) {
      // The box may have been redrawn by the save that ran first
      var now = checkLine(line) || row;
      var problem = now.querySelector("[data-check-problem]");
      now.querySelectorAll("[data-check]").forEach(function (button) { button.disabled = false; });
      var text = why(error, "That could not be saved. Check the connection and try again.");
      if (!problem) { say(text, stopped); return; }
      problem.textContent = text;
      problem.hidden = false;
      if (stopped) say(text, true);
    });
  }

  /* Numbers the server put on the card, shown in their fields. */
  function takeNumbers(values) {
    Object.keys(values).forEach(function (key) {
      var field = leftField(key);
      delete refusedFields[key];
      if (field) {
        field.value = values[key];
        fieldTouched(field);
      }
    });
    showProblems(refusedFields);
  }

  function wireCheck() {
    document.getElementById("dc-check-place").addEventListener("click", function (event) {
      var button = event.target.closest("[data-check], [data-goto]");
      if (!button) return;
      if (button.dataset.goto) goToField(button.dataset.goto);
      else sendCheck(button.closest("[data-line]"), button.dataset.check);
    });
  }

  /* ---------- history ---------- */

  /* "5 → 6". A long text, such as remarks, shows its start; pressing it shows both texts whole, one under the other. */
  function historyChange(row) {
    var change = document.createElement("span");
    var before = row.before || "", after = row.after || "empty";
    var LONG = 80;
    change.className = "dc-history-change";
    if (before.length <= LONG && after.length <= LONG) {
      change.textContent = before ? before + " → " + after : row.after;
      return change;
    }
    var whole = document.createElement("details");
    var short = document.createElement("summary");
    function cut(text) { return text.length > LONG ? text.slice(0, LONG) + "…" : text; }
    short.textContent = "Now: " + cut(after);
    whole.appendChild(short);
    [["Before: ", before || "empty"], ["After: ", after]].forEach(function (part) {
      var line = document.createElement("p");
      line.textContent = part[0] + part[1];
      whole.appendChild(line);
    });
    change.appendChild(whole);
    return change;
  }

  function historyRow(row) {
    var item = document.createElement("li");
    var what = document.createElement("b");
    var by = document.createElement("span");
    what.textContent = row.label || row.kind;
    item.appendChild(what);
    if (row.before || row.after) {
      item.appendChild(historyChange(row));
    }
    by.className = "dc-hint";
    by.textContent = [row.when, row.who || "Not known", row.source, row.reason].filter(Boolean).join(" · ");
    item.appendChild(by);
    return item;
  }

  var historyLines = 200;

  function loadHistory() {
    var list = document.getElementById("dc-history-list");
    var note = document.getElementById("dc-history-note");
    var show = document.getElementById("dc-history-show").value;
    note.textContent = "Loading…";
    fetch(data.urls.history + "?show=" + show + "&most=" + historyLines, { credentials: "same-origin" }).then(readAnswer).then(function (result) {
      var rows = result.body.rows || [];
      list.replaceChildren.apply(list, rows.map(historyRow));
      document.getElementById("dc-history-older").hidden = !result.body.older;
      note.textContent = rows.length ? "" : "Nothing yet. The history starts the day this page was added; earlier changes were not kept.";
    }).catch(function (error) { note.textContent = why(error, "The history could not be loaded. Try again."); });
  }

  function wireHistory() {
    var box = document.getElementById("dc-history");
    box.addEventListener("toggle", function () { if (box.open) loadHistory(); });
    document.getElementById("dc-history-show").addEventListener("change", loadHistory);
    document.getElementById("dc-history-older").addEventListener("click", function () {
      historyLines += 200;
      loadHistory();
    });
  }

  /* ---------- from the records ---------- */

  var readingsShown = data.readings_shown;

  function loadReadings() {
    var note = document.getElementById("dc-readings-note");
    fetch(data.urls.readings + "?most=" + readingsShown, { credentials: "same-origin" }).then(readAnswer).then(function (result) {
      if (!result.ok) throw failed("The readings could not be loaded.");
      var fresh = new DOMParser().parseFromString(result.body.html, "text/html").body;
      var list = document.getElementById("dc-readings-list");
      list.replaceChildren.apply(list, Array.prototype.map.call(fresh.childNodes, function (node) {
        return document.importNode(node, true);
      }));
      document.getElementById("dc-readings-older").hidden = !result.body.older;
      note.textContent = "";
    }).catch(function (error) { note.textContent = why(error, "The readings could not be loaded. Check the connection."); });
  }

  function wireReadings() {
    var box = document.getElementById("dc-readings");
    if (!box) return;
    box.addEventListener("toggle", function () { if (box.open) loadReadings(); });
    document.getElementById("dc-readings-older").addEventListener("click", function () {
      readingsShown += data.readings_shown;
      loadReadings();
    });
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
  // Brought back by the browser's Back button from its memory: the month may have been saved or finished since.
  window.addEventListener("pageshow", function (event) { if (event.persisted) window.location.reload(); });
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
  wireCheck();
  wireLate();
  wireReadings();
  wireHistory();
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
  // Everything above ran, so the buttons work: until now they are grey (editor.html).
  document.getElementById("dc-broken").remove();
  ["dc-settings-open", "dc-check-pdf", "dc-finish-open"].forEach(function (id) {
    document.getElementById(id).disabled = false;
  });
})();
