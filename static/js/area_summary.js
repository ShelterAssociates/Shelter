/*
 * area_summary.js
 * Right-panel summary at city, admin ward and electoral ward level (GET /component/area-summary/).
 * Shown only for the levels switched on for the city (#area_summary_levels). Hooks in
 * master_map_boundaries.js / master_map_breadcrumb.js call areaLevelShown() and areaLevelLeft().
 * Sections are dropdowns, closed until opened; every choice is kept while browsing. A status line
 * (survey in progress, data up to a date) sits under the area's figures.
 * The surface temperature section also holds the heat map's controls (heat_map.js).
 */

var AreaSummary = (function () {
    var levels = null;
    var current = null;
    var data = null;
    var token = 0;
    var rankMeasure = null;
    var hidden = [];
    var yearId = null;
    var OPEN_BY_DEFAULT = {};
    var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    var open = {};

    var KIND_NAMES = { aw: "admin ward", ew: "electoral ward", slum: "slum" };
    var SOURCE_NAMES = { survey: "Household survey", map: "Map layers", satellite: "Satellite image" };

    function num(value, digits) {
        if (value === null || value === undefined) { return "–"; }
        return Number(value).toLocaleString("en-IN", { maximumFractionDigits: digits || 0 });
    }

    function pct(value) {
        return value === null || value === undefined ? "few answers" : Math.round(value * 100) + "%";
    }

    function day(iso) {
        var parts = String(iso || "").split("-");
        if (parts.length !== 3) { return ""; }
        return Number(parts[2]) + " " + MONTHS[Number(parts[1]) - 1] + " " + parts[0];
    }

    function countText(value, unit) {
        if (unit === "m") { return value >= 1000 ? num(value / 1000, 1) + " km" : num(value) + " m"; }
        if (unit === "ha") { return num(value, 1) + " ha"; }
        return num(value);
    }

    function panel() {
        var box = $("#area-summary");
        if (!box.length) {
            box = $('<div id="area-summary" aria-live="polite"></div>');
            $("#right-panel").append(box);
        }
        return box;
    }

    function hideOthers() {
        if (hidden.length) { return; }
        $("#right-panel").children().not("#area-summary").each(function () {
            hidden.push([this, this.style.display]);
            this.style.display = "none";
        });
    }

    function restoreOthers() {
        $.each(hidden, function (i, pair) { pair[0].style.display = pair[1]; });
        hidden = [];
    }

    function enabled(level) {
        if (levels === null) { levels = ($("#area_summary_levels").val() || "").split(",").filter(Boolean); }
        return levels.indexOf(level) > -1;
    }

    function isShown() {
        return !!current;
    }

    function show(level, id) {
        if (!enabled(level) || !id) { hide(); return; }
        if (current && current.level === level && current.id === id && data) { reattach(); return; }
        current = { level: level, id: id };
        data = null;
        var mine = ++token;
        hideOthers();
        $("#right-panel").addClass("active");
        panel().html('<p class="as-note as-pad">Loading summary…</p>');
        $.ajax({ url: "/component/area-summary/", data: { level: level, id: id }, dataType: "json" })
            .done(function (json) {
                if (mine !== token) { return; }
                data = json;
                rankMeasure = null;
                render();
            })
            .fail(function () {
                if (mine !== token) { return; }
                panel().html('<p class="as-note as-pad">Summary not available.</p>');
            });
    }

    function reattach() {
        hideOthers();
        $("#right-panel").addClass("active");
        if (!$("#area-summary").length) { render(); }
    }

    function hide() {
        token++;
        current = null;
        data = null;
        $("#area-summary").remove();
        restoreOthers();
    }

    /* ── rendering ─────────────────────────────────────────────────────── */

    function render() {
        if (!data) { return; }
        var scroll = $("#area-summary").scrollTop() || 0;
        var html = data.slums ? header() + climate() + standsOut() + ranking() + keyNumbers() + topicList() + footer() : header() + climate();
        panel().html(html).scrollTop(scroll);
    }

    function isOpen(key) {
        return open.hasOwnProperty(key) ? open[key] : !!OPEN_BY_DEFAULT[key];
    }

    /* A dropdown section: `note` is the one-line gist shown beside the heading while it is closed. */
    function section(key, title, note, body, nested) {
        return '<details class="' + (nested ? "as-sub-section" : "as-section") + '" data-as-key="' + key + '"' + (isOpen(key) ? " open" : "") + '>' +
            '<summary><span class="as-title">' + title + '</span>' + (note ? '<span class="as-gist">' + note + '</span>' : "") + '</summary>' +
            '<div class="as-body">' + body + '</div></details>';
    }

    /* One short line under the figures: survey still going on, and the latest data used. */
    function status() {
        var d = data;
        var text = d.status && d.status.in_progress ? '<b>Survey in progress</b> · ' : "";
        text += d.survey ? 'data up to ' + day(d.survey.last) + '. ' : "";
        text += 'Figures may change as data is added.';
        return '<p class="as-status-line">' + text + '</p>';
    }

    function header() {
        var d = data;
        var eyebrow = d.level_name + (d.parent ? " · " + d.parent : "");
        var coverage = num(d.slums) + " slum" + (d.slums === 1 ? "" : "s") + " · " + num(d.mapped) + " mapped · " + num(d.surveyed) + " surveyed";
        var grid = [
            ["Houses on the map", num(d.houses)],
            ["Houses surveyed", num(d.households)],
            ["Slum land", num(d.slum_hectares, 1) + " ha"],
            ["Houses per hectare", d.density ? num(d.density) : "–"]
        ];
        var html = '<div class="as-head"><div class="as-eyebrow">' + escapeHtml(eyebrow) + '</div><h3>' + escapeHtml(d.name) + '</h3>';
        if (!d.slums) {
            return html + '<p class="as-empty">No slum is recorded in this area. No data has been collected here yet.</p></div>';
        }
        html += '<div class="as-sub">' + coverage + '</div><div class="as-grid">' + grid.map(function (g) {
            return '<div><b>' + g[1] + '</b><span>' + g[0] + '</span></div>';
        }).join("") + '</div>';
        if (d.survey) {
            var s = d.survey;
            var range = s.from === s.to ? String(s.from) : s.from + "–" + s.to;
            var line = range + (s.from !== s.to ? ", mostly " + s.main_year : "");
            if (s.old_share) { line += " · <b>" + pct(s.old_share) + "</b> of answers 5+ yrs old"; }
            html += '<div class="as-row"><span>Survey</span><span>' + line + '</span></div>';
        }
        return html + status() + '</div>';
    }

    function goLink(kind, id, name) {
        return '<a href="#" class="as-go" data-as-kind="' + escapeHtml(kind) + '" data-as-id="' + escapeHtml(id) + '">' + escapeHtml(name) + '</a>';
    }

    function standsOut() {
        var d = data;
        var body;
        if (d.level === "ew" && d.slums === 1) {
            body = '<p class="as-note">This ward has one slum. Key numbers compare it with its admin ward and the city.</p>';
        } else if (!d.insights.length) {
            body = '<p class="as-note">No ' + escapeHtml(KIND_NAMES[d.children_kind] || "area") + ' is well above the level of ' + escapeHtml(d.name) + ' on any measure.</p>';
        } else {
            body = '<ul class="as-list">';
            $.each(d.insights, function (i, item) {
                var meta = d.measure_labels[item.measure] || {};
                var text = goLink(item.child_kind, item.child_id, item.child) + ": ";
                if (item.measure === "hot_land") {
                    text += countText(item.count, "ha") + " of land, " + pct(item.rate) + " of it, " +
                        escapeHtml(meta.label.replace(/^Land /, "")) + " (" + pct(item.area_rate) + " for " + escapeHtml(d.name) + ").";
                } else {
                    text += countText(item.count, meta.unit) + " · " + escapeHtml(meta.label.charAt(0).toLowerCase() + meta.label.slice(1)) +
                        " (" + pct(item.rate) + " vs " + pct(item.area_rate) + " for " + escapeHtml(d.name) + ").";
                }
                var source = SOURCE_NAMES[meta.source] || "";
                if (meta.source === "survey" && item.survey) { source += " · survey " + item.survey.main_year; }
                body += '<li>' + text + '<div class="as-source">' + source + '</div></li>';
            });
            body += '</ul>';
        }
        var gist = d.insights.length ? d.insights.length + (d.insights.length === 1 ? " finding" : " findings") : "";
        return section("insights", "What stands out", gist, body);
    }

    /* ── surface temperature ───────────────────────────────────────────── */

    function selectedYear() {
        var years = data.heat || [];
        if (!years.length) { return null; }
        var wanted = window.HeatMap && HeatMap.layerId() !== null ? HeatMap.layerId() : yearId;
        var found = years.filter(function (y) { return y.id === wanted; })[0];
        return found || years[0];
    }

    function hotShare(year) {
        var hot = 0;
        for (var i = Math.max(0, year.classes.length - 2); i < year.land_shares.length; i++) { hot += year.land_shares[i]; }
        return hot;
    }

    function hotSentence(year) {
        if (!year.land_shares.length) { return ""; }
        return '<b>' + pct(hotShare(year)) + '</b> of the land in ' + escapeHtml(data.name) + ' was above ' + num(year.hot_from, 2) + ' ' +
            escapeHtml(year.unit) + ' in ' + escapeHtml(year.month) + '.';
    }

    function landBar(year, selected) {
        var html = '<button type="button" class="as-year-bar' + (selected ? " is-selected" : "") + '" data-heat-year="' + escapeHtml(year.id) + '" aria-pressed="' + selected + '">' +
            '<span class="as-year-name">' + escapeHtml(year.month) + '</span><span class="as-stack" aria-hidden="true">';
        $.each(year.land_shares, function (i, share) {
            if (share > 0) {
                html += '<span style="width:' + (share * 100).toFixed(2) + '%;background:' + escapeHtml(year.classes[i].colour) + '"></span>';
            }
        });
        return html + '</span><span class="as-year-hot">' + pct(hotShare(year)) + '</span></button>';
    }

    function climate() {
        var years = data.heat || [];
        if (!years.length) { return ""; }
        var year = selectedYear();
        var heatOn = window.HeatMap && HeatMap.isOn();
        var only = window.HeatMap ? HeatMap.onlyClass() : null;
        var counts = year.classes.map(function () { return 0; });
        $.each(year.slums, function (i, row) { counts[row["class"]]++; });

        var namesOn = window.HeatMap && HeatMap.showNames();
        var body = '<div class="as-toggles" role="group" aria-label="On the map">' +
            '<button type="button" id="as-heat-on" class="as-toggle" aria-pressed="' + !!heatOn + '"><span>Heat map</span><b>' + (heatOn ? "On" : "Off") + '</b></button>' +
            '<button type="button" id="as-heat-names" class="as-toggle" aria-pressed="' + !!namesOn + '"><span>Slum names</span><b>' + (namesOn ? "Shown" : "Hidden") + '</b></button></div>';
        if (years.length > 1) {
            body += '<div class="as-years" role="group" aria-label="Year">';
            $.each(years, function (i, y) {
                body += '<button type="button" data-heat-year="' + escapeHtml(y.id) + '" aria-pressed="' + (y.id === year.id) + '">' + escapeHtml(y.month) + '</button>';
            });
            body += '</div>';
        }
        body += '<div class="as-label">' + escapeHtml(year.title) + ' (' + escapeHtml(year.unit) + ') · slums here</div><ul class="as-legend">';
        for (var i = year.classes.length - 1; i >= 0; i--) {
            var c = year.classes[i];
            var state = only === i ? " is-only" : (only !== null ? " is-dim" : "");
            body += '<li><button type="button" class="as-legend-row' + state + '" data-heat-class="' + i + '" aria-pressed="' + (only === i) + '">' +
                '<i style="background:' + escapeHtml(c.colour) + '"></i><span>' + escapeHtml(c.label) + '</span><em>' + counts[i] + '</em></button></li>';
        }
        body += '</ul><div class="as-hint">' + (only === null ? "Click a range to show only its slums on the map." : '<a href="#" id="as-heat-all">Show all slums</a>') + '</div>';
        if (heatOn) {
            body += '<label class="as-control">Opacity <input type="range" id="as-heat-opacity" min="0.2" max="1" step="0.05" value="' + HeatMap.opacity() + '"></label>';
        }
        body += '<div class="as-label">Land by temperature' + (years.length > 1 ? ", click a year to show it" : "") + '</div>';
        $.each(years, function (i, y) { body += landBar(y, y.id === year.id); });
        body += '<p class="as-note">' + hotSentence(year) + '</p>';
        body += slumList(years, year, only);
        if (year.source) { body += '<div class="as-source">' + escapeHtml(year.source) + '</div>'; }
        return section("climate", "Surface temperature", escapeHtml(year.month) + " · " + pct(hotShare(year)), body);
    }

    function slumList(years, year, only) {
        if (!year.slums.length) { return ""; }
        var byYear = years.map(function (y) {
            var map = {};
            $.each(y.slums, function (i, row) { map[row.id] = row["class"]; });
            return { year: y, classes: map };
        });
        var rows = year.slums.filter(function (row) { return only === null || row["class"] === only; });
        var body = '<ul class="as-climate">';
        $.each(rows, function (i, row) {
            var chips = byYear.map(function (entry) {
                var cls = entry.classes[row.id];
                if (cls === undefined) { return ""; }
                var c = entry.year.classes[cls];
                return '<i style="background:' + escapeHtml(c.colour) + '" title="' + escapeHtml(entry.year.month + ": " + c.label) + '"></i>';
            }).join("");
            body += '<li><a href="#" class="as-heat-slum" data-slum-id="' + escapeHtml(row.id) + '"><span>' + escapeHtml(row.name) + '</span>' +
                '<b class="as-chips">' + chips + '</b><em>' + escapeHtml(year.classes[row["class"]].label) + '</em></a></li>';
        });
        body += '</ul>';
        if (years.length > 1) {
            body += '<p class="as-note">Squares show each year\'s temperature range, ' + years.map(function (y) { return escapeHtml(y.month); }).join(" then ") + '.</p>';
        }
        var title = "Slums" + (only === null ? "" : " in this range");
        return section("climate-slums", title, rows.length + " of " + year.slums.length + ", hottest first", body, true);
    }

    /* ── other sections ────────────────────────────────────────────────── */

    function ranking() {
        var keys = Object.keys(data.ranking);
        if (!keys.length) { return ""; }
        var first = data.insights.length ? data.insights[0].measure : keys[0];
        if (!rankMeasure || keys.indexOf(rankMeasure) < 0) { rankMeasure = keys.indexOf(first) > -1 ? first : keys[0]; }
        var body = '<select id="as-rank-measure" class="as-select" aria-label="Measure">';
        $.each(keys, function (i, key) {
            body += '<option value="' + escapeHtml(key) + '"' + (key === rankMeasure ? " selected" : "") + '>' + escapeHtml(data.measure_labels[key].label) + '</option>';
        });
        body += '</select><ol class="as-rank">';
        var rows = data.ranking[rankMeasure];
        var top = rows[0].count || 1;
        var unit = data.measure_labels[rankMeasure].unit;
        $.each(rows, function (i, row) {
            var year = row.year ? '<span class="as-year">Survey ' + row.year + '</span>' : "";
            body += '<li>' + goLink(row.kind, row.id, row.name) +
                '<span class="as-figure">' + countText(row.count, unit) + (row.rate !== null && row.rate !== undefined ? " · " + pct(row.rate) : "") + '</span>' +
                '<span class="as-bar"><span style="width:' + Math.max(2, row.count / top * 100).toFixed(1) + '%"></span></span>' + year + '</li>';
        });
        body += '</ol>';
        return section("ranking", "Where to act first", escapeHtml(rows[0].name), body);
    }

    function keyValue(value, kind) {
        if (value === undefined || value === null) { return "–"; }
        if (kind === "share") { return pct(value); }
        if (kind === "count") { return num(value); }
        return num(value, value < 10 ? 1 : 0);
    }

    function keyNumbers() {
        var k = data.key_numbers;
        var keys = Object.keys(k.labels).filter(function (key) {
            return k.here[key] !== undefined || k.columns.some(function (c) { return c.values[key] !== undefined; });
        });
        if (!keys.length) { return ""; }
        var body = '<table class="as-table"><thead><tr><th></th><th>Here</th>';
        $.each(k.columns, function (i, c) { body += '<th title="' + escapeHtml(c.name) + '">' + escapeHtml(c.name) + '</th>'; });
        body += '</tr></thead><tbody>';
        $.each(keys, function (i, key) {
            var label = k.labels[key];
            body += '<tr><td>' + escapeHtml(label.label) + '</td><td>' + keyValue(k.here[key], label.kind) + '</td>';
            $.each(k.columns, function (j, c) { body += '<td>' + (label.kind === "count" ? "" : keyValue(c.values[key], label.kind)) + '</td>'; });
            body += '</tr>';
        });
        body += '</tbody></table><p class="as-note">Percentages count only slums where at least half the houses answered.</p>';
        return section("keys", "Key numbers", keys.length + " figures", body);
    }

    function topicList() {
        if (!data.topics.length) { return ""; }
        var body = "";
        $.each(data.topics, function (i, topic) {
            var rows = '<table class="as-table">';
            $.each(topic.items, function (j, item) {
                rows += '<tr><td>' + escapeHtml(item.layer) + '</td><td>' + countText(item.value, item.unit === "m" ? "m" : "") +
                    '</td><td class="as-muted">in ' + num(item.slums) + ' slum' + (item.slums === 1 ? "" : "s") + '</td></tr>';
            });
            body += section("topic-" + i, escapeHtml(topic.name), topic.items.length + " layers", rows + '</table>', true);
        });
        return section("topics", "By topic", data.topics.length + " topics", body);
    }

    function footer() {
        return '<p class="as-foot">Slum figures refresh daily.</p>';
    }

    /* ── navigation ────────────────────────────────────────────────────── */

    function findArea(kind, id) {
        var found = null;
        $.each(parse_data, function (awName, aw) {
            if (kind === "aw" && aw.obj.id === id) { found = aw.obj; return false; }
            $.each(aw.content || {}, function (ewName, ew) {
                if (kind === "ew" && ew.obj.id === id) { found = ew.obj; return false; }
                $.each(ew.content || {}, function (slumName, slum) {
                    if (kind === "slum" && slum.obj.slumId === id) { found = slum.obj; return false; }
                });
                if (found) { return false; }
            });
            if (found) { return false; }
        });
        return found;
    }

    function go(kind, id) {
        var target = findArea(kind, id);
        if (!target) { return; }
        if (kind === "slum") {
            objBreadcrumb.val = target.legend.concat([target.name]);
        }
        target.shape.fire("click");
    }

    /* `toggle` fires after the browser opens or closes a <details>; remember it for the next area. */
    document.addEventListener("toggle", function (e) {
        var el = e.target;
        if (el.tagName === "DETAILS" && el.closest && el.closest("#area-summary") && el.dataset.asKey) {
            open[el.dataset.asKey] = el.open;
        }
    }, true);

    $(document).on("click", "#area-summary .as-go", function (e) {
        e.preventDefault();
        go($(this).data("as-kind"), Number($(this).data("as-id")));
    });
    $(document).on("change", "#as-rank-measure", function () {
        rankMeasure = $(this).val();
        render();
    });
    $(document).on("click", "#area-summary .as-heat-slum", function (e) {
        e.preventDefault();
        if (window.HeatMap) { HeatMap.focusSlum(Number($(this).data("slum-id"))); }
    });
    $(document).on("click", "#as-heat-on", function () {
        if (window.HeatMap) { HeatMap.toggle(!HeatMap.isOn()); }
    });
    $(document).on("click", "#area-summary [data-heat-year]", function () {
        yearId = Number($(this).data("heat-year"));
        if (window.HeatMap) { HeatMap.selectLayer(yearId); }
        render();
    });
    $(document).on("click", "#area-summary .as-legend-row", function () {
        if (!window.HeatMap) { return; }
        var picked = Number($(this).data("heat-class"));
        HeatMap.filterClass(HeatMap.onlyClass() === picked ? null : picked);
    });
    $(document).on("click", "#as-heat-all", function (e) {
        e.preventDefault();
        if (window.HeatMap) { HeatMap.filterClass(null); }
    });
    $(document).on("input change", "#as-heat-opacity", function () {
        if (window.HeatMap) { HeatMap.setOpacity(Number($(this).val())); }
    });
    $(document).on("click", "#as-heat-names", function () {
        if (window.HeatMap) { HeatMap.setShowNames(!HeatMap.showNames()); }
    });

    return {
        show: show, hide: hide, reattach: reattach, isShown: isShown, findArea: findArea, go: go, render: render
    };
}());


/* Called by the map whenever the city, an admin ward or an electoral ward is shown. */
function areaLevelShown(level, id) {
    AreaSummary.show(level, id);
    if (window.HeatMap) { HeatMap.setLevel(level, id); }
}

/* Called when a slum is opened: its own panel takes the right side. */
function areaLevelLeft() {
    AreaSummary.hide();
    if (window.HeatMap) { HeatMap.setLevel("slum"); }
}

/* The level the breadcrumb now points at, after a breadcrumb click. */
function areaLevelFromBreadcrumb() {
    var val = objBreadcrumb ? objBreadcrumb.val : [];
    if (val.length >= 3) { return; }
    if (!val.length) { areaLevelShown("city", Number($("#city_id").val())); return; }
    var aw = parse_data[val[0]];
    if (!aw) { return; }
    if (val.length === 1) { areaLevelShown("aw", aw.obj.id); return; }
    var ew = aw.content[val[1]];
    if (ew) { areaLevelShown("ew", ew.obj.id); }
}
