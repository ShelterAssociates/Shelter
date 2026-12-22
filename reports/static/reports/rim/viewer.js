/* The slum factsheet on screen, for the reports page and the slum map.

   FactsheetViewer.create(element, {gaps: true}) returns {load(url), message(text), clear()}.

   The factsheet is the same document the PDF is made from, shown in a frame so that neither page's styles reach the
   other. Zoom scales the whole frame with a transform: text, tables and pictures always grow and shrink together. */
var FactsheetViewer = (function () {
    "use strict";

    /* CSS px, as set in factsheet.html: a 14 x 15 cm page, 24px between pages, 12px around them. */
    var CM = 96 / 2.54, PAGE_WIDTH = 14 * CM, PAGE_HEIGHT = 15 * CM, GAP = 24, EDGE = 12;
    var STEPS = [0.5, 0.67, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3, 4];
    var MAX_FIT = 2;

    /* A browser refuses to draw text below about 6px, so 6pt text stops shrinking when the browser is zoomed out.
       The frame is laid out at twice its size and scaled back, which keeps every letter above that limit. */
    var LAYOUT = window.CSS && CSS.supports && CSS.supports("zoom", "2") ? 2 : 1;

    function make(tag, className, text) {
        var element = document.createElement(tag);
        if (className) { element.className = className; }
        if (text) { element.textContent = text; }
        return element;
    }

    function button(className, text, label, onClick) {
        var element = make("button", className, text);
        element.type = "button";
        if (label) { element.setAttribute("aria-label", label); element.title = label; }
        element.addEventListener("click", onClick);
        return element;
    }

    function gapsOf(sheet) {
        var found = [], unanswered = Number(sheet.getAttribute("data-unanswered"));
        if (unanswered) { found.push(unanswered + " not answered"); }
        if (!sheet.getAttribute("data-map")) { found.push("no map"); }
        if (sheet.getAttribute("data-photos") === "0") { found.push("no photos"); }
        return found.join(", ");
    }

    function create(root, options) {
        var gaps = Boolean(options && options.gaps);
        var turn = 0, frame = null, stage = null, sheets = [], scale = 1, fitted = true, ratio = window.devicePixelRatio;

        root.classList.add("fv");
        var bar = make("div", "fv-bar"), about = make("span", "fv-about"), percent = make("span", "fv-percent");
        var tools = make("div", "fv-tools"), chips = make("div", "fv-chips"), place = make("div", "fv-place");
        var pane = make("div", "fv-pane");
        percent.setAttribute("aria-live", "polite");
        pane.tabIndex = 0;
        pane.setAttribute("role", "region");
        pane.setAttribute("aria-label", "Factsheet preview");
        tools.appendChild(button("fv-button", "\u2212", "Zoom out", function () { step(-1); }));
        tools.appendChild(percent);
        tools.appendChild(button("fv-button", "+", "Zoom in", function () { step(1); }));
        tools.appendChild(button("fv-button", "Fit width", "", fit));
        if (root.requestFullscreen) {
            tools.appendChild(button("fv-button", "Full screen", "", function () {
                if (document.fullscreenElement) { document.exitFullscreen(); } else { root.requestFullscreen(); }
            }));
        }
        bar.appendChild(about);
        bar.appendChild(tools);
        [bar, chips, place, pane].forEach(function (part) { root.appendChild(part); });
        showBars(false);

        function showBars(on) { [bar, chips, place].forEach(function (part) { part.hidden = !on; }); }

        function pageTop(index) { return (EDGE + index * (PAGE_HEIGHT + GAP)) * scale; }

        function current() {
            var middle = (pane.scrollTop + pane.clientHeight * 0.4) / scale - EDGE;
            return Math.max(0, Math.min(sheets.length - 1, Math.floor(middle / (PAGE_HEIGHT + GAP))));
        }

        /* x, y: the point of the pane that stays where it is; its middle when not given. */
        function zoomTo(next, x, y) {
            if (!stage) { return; }
            if (x === undefined) { x = pane.clientWidth / 2; y = pane.clientHeight / 2; }
            var left = (pane.scrollLeft + x) / scale, top = (pane.scrollTop + y) / scale;
            scale = Math.max(0.3, Math.min(4, next));
            var width = PAGE_WIDTH + 2 * EDGE, height = 2 * EDGE + sheets.length * (PAGE_HEIGHT + GAP);
            stage.style.width = width * scale + "px";
            stage.style.height = height * scale + "px";
            frame.style.width = width * LAYOUT + "px";
            frame.style.height = height * LAYOUT + "px";
            frame.style.transform = "scale(" + scale / LAYOUT + ")";
            pane.scrollLeft = left * scale - x;
            pane.scrollTop = top * scale - y;
            percent.textContent = Math.round(scale * 100) + "%";
            showPlace();
        }

        function step(direction) {
            var next = direction > 0
                ? STEPS.filter(function (s) { return s > scale + 0.01; })[0]
                : STEPS.filter(function (s) { return s < scale - 0.01; }).pop();
            fitted = false;
            if (next) { zoomTo(next); }
        }

        function fit() {
            fitted = true;
            zoomTo(Math.min(MAX_FIT, (pane.clientWidth - 1) / (PAGE_WIDTH + 2 * EDGE)));
        }

        /* A window or menu that changes size refits the page. Browser zoom does not: it changes devicePixelRatio, and
           refitting then would cancel out the very zoom the reader asked for. */
        function resized() {
            if (!pane.clientWidth) { return; }      /* hidden behind the Changes tab */
            if (window.devicePixelRatio !== ratio) {
                ratio = window.devicePixelRatio;
                fitted = false;
            } else if (fitted) {
                fit();
            }
        }

        function wheel(event) {
            if (!event.ctrlKey && !event.metaKey) { return; }
            event.preventDefault();
            var box = pane.getBoundingClientRect(), x = event.clientX, y = event.clientY;
            if (event.currentTarget !== pane) {     /* measured inside the frame, at its own size */
                var inside = frame.getBoundingClientRect();
                x = inside.left + x * scale / LAYOUT;
                y = inside.top + y * scale / LAYOUT;
            }
            fitted = false;
            zoomTo(scale * Math.exp(-Math.max(-60, Math.min(60, event.deltaY)) / 300), x - box.left, y - box.top);
        }

        function key(event) {
            if (event.ctrlKey || event.metaKey || event.altKey) { return; }
            if (event.key === "+" || event.key === "=") { step(1); }
            else if (event.key === "-") { step(-1); }
            else if (event.key === "0") { fit(); }
        }

        function showPlace() {
            if (!sheets.length) { return; }
            var index = current(), section = sheets[index].getAttribute("data-section"), missing = gapsOf(sheets[index]);
            place.textContent = "Page " + (index + 1) + " of " + sheets.length + " \u00b7 " + section +
                (gaps ? " \u00b7 " + (missing || "nothing missing") : "");
            Array.prototype.forEach.call(chips.children, function (chip) {
                var here = chip.textContent === section;
                chip.classList.toggle("is-here", here);
                if (here) { chip.setAttribute("aria-current", "true"); } else { chip.removeAttribute("aria-current"); }
            });
        }

        function build(page) {
            var facts = page.body, version = facts.getAttribute("data-version");
            var submitted = facts.getAttribute("data-submitted");
            sheets = Array.prototype.slice.call(page.querySelectorAll(".sheet"));
            about.textContent = [facts.getAttribute("data-slum"), submitted && submitted !== "NA" ? "Submitted " + submitted : "",
                version ? "Version " + version : ""].filter(Boolean).join(" \u00b7 ");
            chips.textContent = "";
            sheets.forEach(function (sheet, index) {
                if (sheet.classList.contains("sheet--more")) { return; }
                var missing = gaps && gapsOf(sheet);
                var chip = button("fv-chip" + (missing ? " has-gaps" : ""), sheet.getAttribute("data-section"), "",
                    function () { pane.scrollTop = pageTop(index); });
                if (missing) { chip.title = missing; }
                chips.appendChild(chip);
            });
            page.body.style.zoom = LAYOUT;
            page.addEventListener("wheel", wheel, { passive: false });
            page.addEventListener("keydown", key);
        }

        function message(text) {
            turn += 1;
            frame = stage = null;
            sheets = [];
            showBars(false);
            pane.textContent = "";
            pane.appendChild(make("div", "fv-message", text));
        }

        /* Resolves true once the factsheet is on screen, false when a later load or message has replaced this one;
           rejects with an Error whose status is the server's when it has no factsheet to show. */
        function load(url) {
            message("Loading the factsheet\u2026");
            var mine = turn;
            return fetch(url, { credentials: "same-origin" }).then(function (response) {
                if (!response.ok) {
                    var error = new Error("The factsheet could not be loaded.");
                    error.status = response.status;
                    throw error;
                }
                return response.text();
            }).then(function (html) {
                if (mine !== turn) { return false; }
                return new Promise(function (resolve) {
                    var holder = make("div", "fv-stage"), next = make("iframe", "fv-frame");
                    next.title = "Slum factsheet";
                    next.setAttribute("scrolling", "no");
                    next.addEventListener("load", function () {
                        if (mine !== turn) { resolve(false); return; }
                        frame = next;
                        stage = holder;
                        ratio = window.devicePixelRatio;
                        build(next.contentDocument);
                        pane.removeChild(pane.firstChild);
                        holder.classList.add("is-ready");
                        showBars(true);
                        pane.scrollTop = 0;
                        fit();
                        pane.scrollTop = 0;
                        showPlace();
                        resolve(true);
                    });
                    next.srcdoc = html;
                    holder.appendChild(next);
                    pane.appendChild(holder);
                });
            }).catch(function (error) {
                if (mine !== turn) { return false; }
                message(error.message);
                throw error;
            });
        }

        pane.addEventListener("wheel", wheel, { passive: false });
        pane.addEventListener("keydown", key);
        pane.addEventListener("scroll", showPlace);
        if (window.ResizeObserver) { new ResizeObserver(resized).observe(pane); }
        else { window.addEventListener("resize", resized); }

        return {
            load: load,
            message: message,
            clear: function () { message(""); }
        };
    }

    return { create: create };
}());
