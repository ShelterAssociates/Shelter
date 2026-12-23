/* Donor report card editor, "Adjust layout" mode: drag a block of the card a little, nudge it with the
 * arrow keys, resize a logo or icon a little, choose which part of a photo shows.
 * Loaded after editor.js by reports/templates/reports/donor_report/editor.html and works through
 * window.donorCard. The server keeps only known blocks and clamps every number (clean_layout); the limits
 * here are the same ones, so what is dragged is what is saved. */
(function () {
  "use strict";
  var editor = window.donorCard;
  if (!editor) return;

  var LIMIT = 40;
  // [farthest to a side, farthest down] of the blocks that would leave the page: MOVE_LIMITS in services/donor_card.py
  var LIMITS = { work_table: [20, 40], remarks: [20, 40], photo: [16, 40], caption: [16, 40], footer: [20, 8] };
  var SMALLEST = 0.7;
  var LARGEST = 1.3;
  // Designed sizes in px, as in partials/card_styles.html and page_shape() in services/donor_card.py; the icons
  // are smaller on a card with many slums, cards or photos (DENSE).
  var DENSE = {
    deliverable_icon: { inside: ".tight", sizes: { width: 122 } },
    beneficiary_icon: { inside: ".b-many", sizes: { height: 42 } }
  };
  var SIZED = {
    sa_logo: { height: 34 },
    donor_logo: { maxWidth: 160, maxHeight: 50 },
    deliverable_icon: { width: 150 },
    beneficiary_icon: { height: 56 }
  };
  var NAMES = {
    sa_logo: "Shelter logo", title: "Title", month: "Month", project_bar: "Project line",
    donor_details: "Donor details", donor_logo: "Donor logo", work_table: "Work progress table",
    remarks: "Remarks", footer: "Footer", deliverable_name: "Deliverable name",
    deliverable_icon: "Deliverable icon and number", deliverable_value: "Deliverable number",
    deliverable_bar: "Progress bar", deliverable_percent: "Percentage", beneficiary_icon: "Beneficiary icon",
    beneficiary_text: "Beneficiary number and name", photo: "Photo", caption: "Caption"
  };
  var FRAME_STYLE =
    "body.dc-layout [data-block],body.dc-layout [data-field]{cursor:move}" +
    "body.dc-layout [data-field]:hover{outline:none}" +
    "body.dc-layout [data-block]:hover{outline:1px dashed #3d6a96;outline-offset:2px}" +
    "body.dc-layout .dc-picked,body.dc-layout .dc-picked:hover{outline:2px solid #e8b923;outline-offset:2px}" +
    "body.dc-layout img{-webkit-user-drag:none}";

  var layout = JSON.parse(JSON.stringify(editor.layout || {}));
  var on = false;
  var picked = null;
  var drag = null;
  var wired = false;

  var bar = document.getElementById("dc-layout-bar");
  var nameLine = document.getElementById("dc-layout-name");
  var placeLine = document.getElementById("dc-layout-place");
  var sizeLabel = document.getElementById("dc-layout-size-label");
  var sizeInput = document.getElementById("dc-layout-size");
  var sizeText = document.getElementById("dc-layout-size-text");
  var resetOne = document.getElementById("dc-layout-reset");
  var forProject = document.getElementById("dc-layout-project");
  var modeNote = document.getElementById("dc-mode-note");
  var EDIT_NOTE = modeNote.textContent;
  var LAYOUT_NOTE = "Drag a block, or pick it and use the arrow keys. Hold Alt and drag a photo to choose the part that shows.";

  function kindOf(key) {
    return key.split(":")[0];
  }

  function frameDocument() {
    return editor.frameDocument();
  }

  function blockOf(key) {
    return frameDocument().querySelector('[data-block="' + key + '"]');
  }

  function limitsOf(key) {
    return LIMITS[kindOf(key)] || [LIMIT, LIMIT];
  }

  function placeOf(key) {
    return layout[key] || { dx: 0, dy: 0 };
  }

  function within(value, low, high) {
    return Math.max(low, Math.min(high, value));
  }

  function draw(key) {
    var block = blockOf(key);
    if (!block) return;
    var place = placeOf(key);
    var dense = DENSE[kindOf(key)];
    var sizes = dense && block.closest(dense.inside) ? dense.sizes : SIZED[kindOf(key)];
    var scaled = place.scale && place.scale !== 1;
    block.style.position = place.dx || place.dy ? "relative" : "";
    block.style.left = place.dx || place.dy ? place.dx + "px" : "";
    block.style.top = place.dx || place.dy ? place.dy + "px" : "";
    Object.keys(sizes || {}).forEach(function (name) {
      block.style[name] = scaled ? Math.round(sizes[name] * place.scale) + "px" : "";
    });
  }

  function change(key, values) {
    var place = Object.assign({}, placeOf(key), values);
    var most = limitsOf(key);
    place.dx = within(Math.round(place.dx), -most[0], most[0]);
    place.dy = within(Math.round(place.dy), -LIMIT, most[1]);
    if (SIZED[kindOf(key)]) place.scale = within(Math.round((place.scale || 1) * 100) / 100, SMALLEST, LARGEST);
    else delete place.scale;
    if (place.scale === 1) delete place.scale;
    if (place.dx || place.dy || place.scale) layout[key] = place;
    else delete layout[key];
    draw(key);
    describe();
    editor.measure();
  }

  function send() {
    editor.note(null, "layout", JSON.parse(JSON.stringify(layout)));
    if (forProject.checked) editor.note(null, "layout_for_project", true);
  }

  function describe() {
    var sized = picked && SIZED[kindOf(picked)];
    var place = picked ? placeOf(picked) : null;
    var number = picked && picked.indexOf(":") > 0 && /^(photo|caption)$/.test(kindOf(picked)) ? " " + picked.split(":")[1] : "";
    nameLine.textContent = picked ? NAMES[kindOf(picked)] + number : "Pick a block on the card.";
    placeLine.textContent = picked ? "moved " + place.dx + " across, " + place.dy + " down (limit " + limitsOf(picked)[0] +
      " across, " + limitsOf(picked)[1] + " down)" : "";
    sizeLabel.hidden = !sized;
    if (sized) {
      sizeInput.value = Math.round((place.scale || 1) * 100);
      sizeText.textContent = sizeInput.value + "%";
    }
    resetOne.disabled = !picked || !layout[picked];
  }

  function pick(key) {
    var doc = frameDocument();
    doc.querySelectorAll(".dc-picked").forEach(function (block) { block.classList.remove("dc-picked"); });
    picked = key;
    if (key && blockOf(key)) blockOf(key).classList.add("dc-picked");
    describe();
  }

  /* ---------- photos: which part shows ---------- */

  function photoPlace(image) {
    var parts = (image.style.objectPosition || "50% 50%").split(" ").map(function (part) { return parseInt(part, 10); });
    return [isNaN(parts[0]) ? 50 : parts[0], isNaN(parts[1]) ? 50 : parts[1]];
  }

  function movePhoto(event) {
    var x = within(Math.round(drag.place[0] - (event.clientX - drag.x) / drag.frame.width * 100), 0, 100);
    var y = within(Math.round(drag.place[1] - (event.clientY - drag.y) / drag.frame.height * 100), 0, 100);
    drag.image.style.objectPosition = x + "% " + y + "%";
    drag.now = [x, y];
  }

  /* ---------- pointer and keys ---------- */

  function down(event) {
    if (!on || event.button) return;
    var block = event.target.closest("[data-block]");
    if (!block) {
      pick(null);
      return;
    }
    event.preventDefault();
    var key = block.dataset.block;
    var image = block.querySelector("img");
    pick(key);
    editor.hold(true);
    if (event.altKey && kindOf(key) === "photo" && image) {
      drag = { photo: true, key: key, image: image, x: event.clientX, y: event.clientY, place: photoPlace(image),
               frame: block.getBoundingClientRect() };
    } else {
      drag = { key: key, x: event.clientX, y: event.clientY, dx: placeOf(key).dx, dy: placeOf(key).dy };
    }
  }

  function move(event) {
    if (!drag) return;
    if (drag.photo) movePhoto(event);
    else change(drag.key, { dx: drag.dx + event.clientX - drag.x, dy: drag.dy + event.clientY - drag.y });
  }

  function up() {
    if (!drag) return;
    var done = drag;
    drag = null;
    if (done.photo && done.now) {
      var photo = editor.photos()[Number(done.key.split(":")[1]) - 1];
      if (photo) editor.note("photo_positions", String(photo.id), done.now);
    } else if (!done.photo) {
      send();
    }
    editor.hold(false);
  }

  function keys(event) {
    if (!on || !picked) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) return;
    var step = event.shiftKey ? 5 : 1;
    var by = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
    if (!by) return;
    event.preventDefault();
    change(picked, { dx: placeOf(picked).dx + by[0], dy: placeOf(picked).dy + by[1] });
    send();
  }

  function wire() {
    var doc = frameDocument();
    if (wired || !doc || !doc.querySelector(".container")) return;
    wired = true;
    var style = doc.createElement("style");
    style.textContent = FRAME_STYLE;
    doc.head.appendChild(style);
    doc.addEventListener("pointerdown", down);
    doc.addEventListener("pointermove", move);
    doc.addEventListener("pointerup", up);
    doc.addEventListener("pointercancel", up);
    doc.addEventListener("dragstart", function (event) { if (on) event.preventDefault(); });
    doc.addEventListener("keydown", keys);
    document.addEventListener("keydown", keys);
    document.addEventListener("pointerup", up);
  }

  function setMode(name) {
    on = name === "layout";
    editor.setMode(name);
    frameDocument().body.classList.toggle("dc-layout", on);
    bar.hidden = !on;
    modeNote.textContent = on ? LAYOUT_NOTE : EDIT_NOTE;
    document.querySelectorAll("#dc-modes .dc-tab").forEach(function (tab) {
      tab.classList.toggle("dc-tab-on", tab.dataset.mode === name);
      tab.setAttribute("aria-selected", tab.dataset.mode === name ? "true" : "false");
    });
    pick(null);
  }

  document.getElementById("dc-modes").addEventListener("click", function (event) {
    var name = event.target.dataset && event.target.dataset.mode;
    if (name) setMode(name);
  });
  sizeInput.addEventListener("input", function () {
    if (picked) change(picked, { scale: Number(sizeInput.value) / 100 });
  });
  sizeInput.addEventListener("change", send);
  resetOne.addEventListener("click", function () {
    if (!picked) return;
    delete layout[picked];
    draw(picked);
    describe();
    editor.measure();
    send();
  });
  document.getElementById("dc-layout-reset-all").addEventListener("click", function () {
    var moved = Object.keys(layout);
    layout = {};
    moved.forEach(draw);
    describe();
    editor.measure();
    send();
  });
  forProject.addEventListener("change", function () {
    if (forProject.checked) send();
  });

  editor.page.addEventListener("dc:ready", wire);
  editor.page.addEventListener("dc:drawn", function () {
    if (picked && blockOf(picked)) blockOf(picked).classList.add("dc-picked");
  });
  wire();
})();
