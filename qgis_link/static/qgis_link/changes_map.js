/* Draws one slum's houses as SVG from the data in the page: no map service, no library. Names and values from the data
   only ever become text nodes and attributes, never HTML. The list beside the map says the same without this file. */
(function () {
  "use strict";

  var SVG = "http://www.w3.org/2000/svg";
  var SIZE = 1000, MOST = 60, STEP = 1.6, MARGIN = 0.04;
  var MARKED = 60, NUMBERED = 140;

  var box = document.querySelector("[data-ql-map]");
  var source = document.getElementById("ql-map-data");
  var stage = box && box.querySelector(".ql-stage");
  if (!stage || !source) return;

  var svg = stage.querySelector("svg");
  var tools = box.querySelector(".ql-map-tools");
  var said = box.querySelector("[data-ql-map-said]");
  var list = box.querySelector(".ql-houses");
  var kept = JSON.parse(source.textContent);
  var data = kept.map, titles = kept.titles;

  function make(name, parent, attributes) {
    var node = document.createElementNS(SVG, name);
    Object.keys(attributes || {}).forEach(function (key) { node.setAttribute(key, attributes[key]); });
    if (parent) parent.appendChild(node);
    return node;
  }

  /* -- places: longitude and latitude to map units, north up ------------------ */

  var bounds = data.bounds;
  if (!bounds || bounds.length !== 4 || !bounds.every(isFinite)) return;
  var west = bounds[0], north = bounds[3];
  /* A degree of longitude is shorter than one of latitude, by the cosine of the latitude. */
  var narrow = Math.cos((bounds[1] + north) / 2 * Math.PI / 180);
  var wide = (bounds[2] - west) * narrow, high = north - bounds[1];
  var scale = SIZE / (Math.max(wide, high) || 1);

  function place(point) { return [(point[0] - west) * narrow * scale, (north - point[1]) * scale]; }
  function short(number) { return Math.round(number * 100) / 100; }

  function path(ring) {
    return "M" + ring.map(function (point) {
      var at = place(point);
      return short(at[0]) + " " + short(at[1]);
    }).join("L") + "Z";
  }

  function around(ring) {
    var first = place(ring[0]), found = { left: first[0], right: first[0], top: first[1], low: first[1] };
    ring.forEach(function (point) {
      var at = place(point);
      found.left = Math.min(found.left, at[0]); found.right = Math.max(found.right, at[0]);
      found.top = Math.min(found.top, at[1]); found.low = Math.max(found.low, at[1]);
    });
    found.x = (found.left + found.right) / 2;
    found.y = (found.top + found.low) / 2;
    return found;
  }

  function outline(shape) {
    var many = !shape ? [] : shape.type === "MultiPolygon" ? shape.coordinates : shape.type === "Polygon" ? [shape.coordinates] : [];
    return many.map(function (rings) { return rings.map(path).join(""); }).join("");
  }

  /* -- drawing: the unchanged houses are one single path, so 3,000 of them stay light ------------ */

  make("path", svg, { "class": "ql-outline", "fill-rule": "evenodd", d: outline(data.outline) });
  var plain = make("path", svg, { "class": "ql-plain" });
  var numbers = make("g", svg, { "aria-hidden": "true" });
  var shapes = make("g", svg), pins = make("g", svg);
  var unchanged = [], changed = [], grey = [];

  data.houses.forEach(function (house) {
    if (!house.shape || house.shape.length < 3) return;
    var spot = around(house.shape);
    spot.no = String(house.no);
    if (!house.changed) {
      grey.push(path(house.shape));
      unchanged.push(spot);
      return;
    }
    var look = "ql-changed ql-mark--" + house.changed;
    var group = make("g", shapes, { "class": look });
    make("path", group, { "class": "ql-shape", d: path(house.shape) });
    spot.pin = make("g", pins, { "class": look });
    make("use", spot.pin, { "class": "ql-pin", href: "#ql-mark-" + house.changed });
    spot.label = make("text", spot.pin, { x: 11, y: 4 });
    [group, spot.pin].forEach(function (node) {
      node.insertBefore(make("title"), node.firstChild).textContent = "House " + spot.no + ": " + (titles[house.changed] || house.changed);
      node.addEventListener("click", function () { if (!dragged) choose(spot.no, false); });
    });
    spot.nodes = [group, spot.pin];
    changed.push(spot);
  });
  plain.setAttribute("d", grey.join(""));

  /* -- the part of the map in view --------------------------------------------- */

  var middle = { x: wide * scale / 2, y: high * scale / 2 };
  var view = { x: middle.x, y: middle.y, zoom: 1 };
  var planned = 0;

  function measures() {
    var across = stage.clientWidth || 600, down = stage.clientHeight || 460, room = 1 + 2 * MARGIN;
    var whole = Math.max(wide * scale * room / across, high * scale * room / down) || 1;
    return { across: across, down: down, whole: whole, unit: whole / view.zoom };
  }

  function inside(low, value, top) { return Math.max(low, Math.min(top, value)); }

  /* Which house numbers fit: those in view, changed houses first, none on top of another. */
  function writeNumbers(unit, left, top, right, low) {
    var taken = [];
    /* side: 1 when the text begins at x, -1 when it ends there, 0 when x is its middle */
    function free(x, y, text, side) {
      var half = text.length * 3.6 + 2, at = x + side * half;
      if (taken.some(function (one) { return Math.abs(one[0] - at) < one[2] + half && Math.abs(one[1] - y) < 14; })) return false;
      taken.push([at, y, half]);
      return true;
    }
    function seen(spot) { return spot.x > left && spot.x < right && spot.y > top && spot.y < low; }
    var near = changed.filter(seen), others = unchanged.filter(seen);
    changed.forEach(function (spot) { spot.label.textContent = ""; });
    near.forEach(function (spot) { taken.push([spot.x / unit, spot.y / unit, 8]); });
    if (near.length <= MARKED) near.forEach(function (spot) {
      function beside(side) { return free(spot.x / unit + side * 11, spot.y / unit, spot.no, side); }
      var side = beside(1) ? 1 : beside(-1) ? -1 : 0;
      if (!side) return;
      spot.label.setAttribute("x", side * 11);
      spot.label.setAttribute("text-anchor", side > 0 ? "start" : "end");
      spot.label.textContent = spot.no;
    });
    while (numbers.firstChild) numbers.removeChild(numbers.firstChild);
    if (near.length + others.length > NUMBERED) return;
    others.forEach(function (spot) {
      if ((spot.right - spot.left) / unit < 12 || !spot.no || !free(spot.x / unit, spot.y / unit, spot.no, 0)) return;
      make("text", numbers, { "class": "ql-no", y: 4, transform: "translate(" + short(spot.x) + " " + short(spot.y) + ") scale(" + unit + ")" })
        .textContent = spot.no;
    });
  }

  function draw() {
    planned = 0;
    var now = measures(), unit = now.unit;
    if (view.zoom <= 1) { view.x = middle.x; view.y = middle.y; }
    view.x = inside(0, view.x, wide * scale);
    view.y = inside(0, view.y, high * scale);
    var across = now.across * unit, down = now.down * unit, left = view.x - across / 2, top = view.y - down / 2;
    svg.setAttribute("viewBox", [left, top, across, down].map(short).join(" "));
    changed.forEach(function (spot) {
      spot.pin.setAttribute("transform", "translate(" + short(spot.x) + " " + short(spot.y) + ") scale(" + unit + ")");
    });
    writeNumbers(unit, left, top, left + across, top + down);
    stage.classList.toggle("is-near", view.zoom > 1);
    tools.querySelectorAll("[data-ql-move]").forEach(function (button) {
      var act = button.getAttribute("data-ql-move");
      /* Not `disabled`: a button that is switched off under the finger would lose the keyboard's place. */
      button.setAttribute("aria-disabled", String(act === "in" ? view.zoom >= MOST : view.zoom <= 1));
    });
  }

  function plan() { if (!planned) planned = window.requestAnimationFrame(draw); }

  function move(act) {
    var now = measures(), part = { x: now.across * now.unit / 4, y: now.down * now.unit / 4 };
    if (act === "in") view.zoom = Math.min(MOST, view.zoom * STEP);
    else if (act === "out") view.zoom = view.zoom / STEP < 1.05 ? 1 : view.zoom / STEP;
    else if (act === "all") view.zoom = 1;
    else if (view.zoom <= 1) return false;
    else if (act === "left") view.x -= part.x;
    else if (act === "right") view.x += part.x;
    else if (act === "up") view.y -= part.y;
    else if (act === "down") view.y += part.y;
    else return false;
    plan();
    return true;
  }

  /* -- choosing a house, on the map or in the list ------------------------------ */

  function choose(number, go) {
    var found = changed.filter(function (spot) { return spot.no === number; });
    changed.forEach(function (spot) {
      spot.nodes.forEach(function (node) { node.classList.toggle("is-chosen", spot.no === number); });
    });
    list.querySelectorAll("[data-ql-item]").forEach(function (item) {
      var is = item.getAttribute("data-ql-item") === number;
      item.classList.toggle("is-chosen", is);
      if (is && !go) list.scrollTop += item.getBoundingClientRect().top - list.getBoundingClientRect().top - 8;
    });
    if (!found.length) return;
    if (go) {
      var size = Math.max(found[0].right - found[0].left, found[0].low - found[0].top) || 1;
      view.zoom = inside(1, Math.max(view.zoom, measures().whole * 60 / size), MOST);
      view.x = found[0].x;
      view.y = found[0].y;
      plan();
    }
    said.textContent = "House " + number + (go ? " is in the middle of the map." : " is marked in the list.");
  }

  var drawn = {};
  changed.forEach(function (spot) { drawn["house " + spot.no] = true; });
  list.querySelectorAll("[data-ql-house]").forEach(function (button) {
    var number = button.getAttribute("data-ql-house");
    if (!drawn["house " + number]) return;
    button.disabled = false;
    button.addEventListener("click", function () { choose(number, true); });
  });

  /* -- buttons, keys and dragging ------------------------------------------------ */

  var KEYS = { "+": "in", "=": "in", "-": "out", "0": "all", ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };

  tools.addEventListener("click", function (event) {
    var button = event.target.closest("[data-ql-move]");
    if (button) move(button.getAttribute("data-ql-move"));
  });
  stage.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || !KEYS.hasOwnProperty(event.key)) return;
    if (move(KEYS[event.key])) event.preventDefault();
  });

  var from = null, dragged = false;
  svg.addEventListener("pointerdown", function (event) {
    dragged = false;
    if (event.button || view.zoom <= 1) return;
    from = { x: event.clientX, y: event.clientY, left: view.x, top: view.y };
  });
  svg.addEventListener("pointermove", function (event) {
    if (!from) return;
    var right = event.clientX - from.x, down = event.clientY - from.y;
    if (!dragged && Math.abs(right) + Math.abs(down) < 5) return;
    if (!dragged) {
      dragged = true;
      svg.setPointerCapture(event.pointerId);
      stage.classList.add("is-moving");
    }
    var unit = measures().unit;
    view.x = from.left - right * unit;
    view.y = from.top - down * unit;
    plan();
  });
  ["pointerup", "pointercancel"].forEach(function (name) {
    svg.addEventListener(name, function () {
      from = null;
      stage.classList.remove("is-moving");
    });
  });
  window.addEventListener("resize", plan);

  stage.hidden = false;
  tools.hidden = false;
  box.querySelector("[data-ql-map-off]").hidden = true;
  draw();
})();
