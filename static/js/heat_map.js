/*
 * heat_map.js
 * Heat map layers (GET /component/heat-maps/<city_id>/) over the city map: the classified image
 * drawn pixel-sharp, each slum marked in its class colour with a label, a class filter and a
 * year switch. Available at city and ward level; off inside a slum. Its controls live in the
 * right-panel summary (area_summary.js); a small map control is used only where that panel is
 * not shown.
 */

var HeatMap = (function () {
    var layers = [];
    var layer = null;
    var on = false;
    var opacityValue = 0.8;
    var only = null;
    var names = false;
    var focusId = null;
    var level = "city";
    var areaId = null;
    var mask = null;
    var overlay = null;
    var marks = null;
    var control = null;
    var ready = false;
    var dimmed = [];
    var pinRenderer = null;

    function init() {
        if ($("#has_heat_map").val() !== "1" || !window.map) { return; }
        $.getJSON("/component/heat-maps/" + Number($("#city_id").val()) + "/").done(function (json) {
            layers = json.layers || [];
            if (!layers.length) { return; }
            layer = layers[0];
            map.createPane("heatPane").style.zIndex = 350;
            map.getPane("heatPane").style.pointerEvents = "none";
            map.createPane("heatMarkPane").style.zIndex = 620;
            /* Click-through: its canvas stays on the map after the heat map is off and would block slum clicks. */
            map.getPane("heatMarkPane").style.pointerEvents = "none";
            pinRenderer = L.svg({ pane: "heatMarkPane" });
            map.createPane("heatMaskPane").style.zIndex = 360;
            map.getPane("heatMaskPane").style.pointerEvents = "none";
            ready = true;
            setLevel(level);
            changed();
        });
    }

    /* After any change: redraw what is on the map and refresh whichever controls are showing. */
    function changed() {
        if (on && level !== "slum") { draw(); } else { clear(); }
        var inPanel = window.AreaSummary && AreaSummary.isShown();
        if (inPanel) {
            if (control) { map.removeControl(control); control = null; }
            AreaSummary.render();
        } else if (ready && level !== "slum") {
            if (!control) { addControl(); }
            renderControl();
        }
    }

    function setLevel(newLevel, id) {
        level = newLevel;
        areaId = id || null;
        if (!ready) { return; }
        if (level === "slum") {
            clear();
            if (control) { map.removeControl(control); control = null; }
            return;
        }
        changed();
    }

    function toggle(state) {
        on = !!state;
        changed();
        if (!on) { return; }
        var ward = currentWard();
        if (ward) { fitWhole(ward.shape.getBounds()); } else if (level === "city") { showCity(); }
    }

    function selectLayer(id) {
        var found = layers.filter(function (l) { return l.id === id; })[0];
        if (!found || found === layer) { return; }
        layer = found;
        changed();
    }

    function filterClass(index) {
        only = index;
        if (only !== null && !on) { on = true; }
        changed();
    }

    function setOpacity(value) {
        opacityValue = value;
        if (overlay) { overlay.setOpacity(opacityValue); }
    }

    function setShowNames(value) {
        names = !!value;
        if (names && !on) { on = true; }
        changed();
    }

    function clear() {
        if (mask) { map.removeLayer(mask); mask = null; }
        if (overlay) { map.removeLayer(overlay); overlay = null; }
        if (marks) { map.removeLayer(marks); marks = null; }
        dimPolygons(false);
    }

    function draw() {
        if (!layer) { return; }
        if (overlay && overlay._url !== layer.image) { map.removeLayer(overlay); overlay = null; }
        if (!overlay) {
            overlay = L.imageOverlay(layer.image, layer.bounds, {
                pane: "heatPane", opacity: opacityValue, interactive: false, className: "heat-overlay",
                alt: layer.title + ", " + layer.month
            }).addTo(map);
        } else {
            overlay.setOpacity(opacityValue);
        }
        dimPolygons(true);
        drawMask();
        drawMarks();
    }

    function currentWard() {
        if ((level !== "aw" && level !== "ew") || !areaId || !window.AreaSummary) { return null; }
        return AreaSummary.findArea(level, areaId);
    }

    function rings(latlngs) {
        if (L.LineUtil.isFlat(latlngs)) { return [latlngs]; }
        return latlngs.reduce(function (all, part) { return all.concat(rings(part)); }, []);
    }

    /* At ward level: fade everything outside the ward and outline it, so the ward's heat stands out. */
    function drawMask() {
        if (mask) { map.removeLayer(mask); mask = null; }
        var ward = currentWard();
        if (!ward) { return; }
        var world = [[-89, -179], [-89, 179], [89, 179], [89, -179]];
        var holes = rings(ward.shape.getLatLngs());
        mask = L.layerGroup([
            L.polygon([world].concat(holes), { pane: "heatMaskPane", interactive: false, stroke: false, fillColor: "#1d2b36", fillOpacity: 0.45 }),
            L.polygon(holes, { pane: "heatMarkPane", interactive: false, fill: false, color: "#ffffff", weight: 5, opacity: 0.9 }),
            L.polygon(holes, { pane: "heatMarkPane", interactive: false, fill: false, color: "#1a5276", weight: 2.5, opacity: 1 })
        ]).addTo(map);
    }

    /* Ward and slum fills would tint the heat colours: keep their outlines, drop the fill. */
    function dimPolygons(dim) {
        if (!dim) {
            $.each(dimmed, function (i, pair) { pair[0].setStyle({ fillOpacity: pair[1] }); });
            dimmed = [];
            return;
        }
        $.each(arr_poly_disp, function (i, poly) {
            var shape = poly.shape;
            if (!shape || !shape.setStyle || dimmed.some(function (pair) { return pair[0] === shape; })) { return; }
            dimmed.push([shape, shape.options.fillOpacity]);
            shape.setStyle({ fillOpacity: 0 });
        });
    }

    function visibleSlums() {
        var shown = {};
        $.each(arr_poly_disp, function (i, poly) { if (poly.type === "Slum") { shown[poly.slumId] = poly; } });
        return shown;
    }

    function drawMarks() {
        if (marks) { map.removeLayer(marks); }
        marks = L.layerGroup().addTo(map);
        var shown = visibleSlums();
        $.each(layer.slums, function (i, row) {
            var poly = shown[row.id];
            if (!poly) { return; }
            var cls = layer.classes[row["class"]];
            if (only !== null && row["class"] !== only && row.id !== focusId) { return; }
            var focused = row.id === focusId;
            var geo = poly.shape.toGeoJSON();
            L.geoJSON(geo, { pane: "heatMarkPane", interactive: false, style: { color: "#ffffff", weight: focused ? 7 : 5, opacity: 0.95, fill: false } }).addTo(marks);
            L.geoJSON(geo, { pane: "heatMarkPane", interactive: false, style: { color: focused ? "#1d2b36" : cls.colour, weight: focused ? 3.5 : 2.5, opacity: 1, fill: false } }).addTo(marks);
            var pin = L.circleMarker(poly.shape.getBounds().getCenter(), {
                pane: "heatMarkPane", renderer: pinRenderer, radius: focused ? 9 : 7, color: "#1d2b36", weight: 1.5,
                fillColor: cls.colour, fillOpacity: 1
            }).addTo(marks);
            var label = escapeHtml(row.name) + ' <span class="heat-label-range">' + escapeHtml(cls.label + " " + layer.unit) + '</span>';
            var permanent = names || focused;
            pin.bindTooltip(label, { permanent: permanent, direction: "right", offset: [10, 0], className: "heat-label", opacity: 1 });
            pin.bindPopup(popup(row), { autoPan: true });
            pin.on("click", function () { focusId = row.id; });
        });
    }

    function classText(l, index) {
        var c = l.classes[index];
        return c.label + " " + l.unit;
    }

    function popup(row) {
        var cls = layer.classes[row["class"]];
        var html = '<div class="heat-popup"><b>' + escapeHtml(row.name) + '</b><div>' + escapeHtml(layer.title) + ', ' + escapeHtml(layer.month) + '</div>' +
            '<div class="heat-popup-class"><i style="background:' + escapeHtml(cls.colour) + '"></i>' + escapeHtml(classText(layer, row["class"])) + '</div>';
        var parts = [];
        $.each(row.shares, function (i, share) {
            if (share >= 0.01) { parts.push(Math.round(share * 100) + "% " + escapeHtml(layer.classes[i].label)); }
        });
        if (parts.length > 1) { html += '<div class="heat-popup-parts">Land: ' + parts.reverse().join(", ") + '</div>'; }
        $.each(layers, function (i, other) {
            if (other === layer) { return; }
            var match = other.slums.filter(function (r) { return r.id === row.id; })[0];
            if (match) {
                html += '<div class="heat-popup-parts">' + escapeHtml(other.month) + ': ' + escapeHtml(classText(other, match["class"])) + '</div>';
            }
        });
        return html + '<a href="#" class="heat-open-slum" data-slum-id="' + escapeHtml(row.id) + '">Open slum details</a></div>';
    }

    function focusSlum(id) {
        var poly = visibleSlums()[id] || (window.AreaSummary && AreaSummary.findArea("slum", id));
        if (!poly || !layer) { return; }
        focusId = id;
        var row = layer.slums.filter(function (r) { return r.id === id; })[0];
        if (only !== null && row && row["class"] !== only) { only = null; }
        on = true;
        changed();
        var bounds = poly.shape.getBounds();
        map.flyTo(bounds.getCenter(), Math.min(17, Math.floor(map.getBoundsZoom(bounds.pad(0.6)))), { duration: 0.8 });
    }

    /* ── map control, only where the summary panel is not shown ───────── */

    function addControl() {
        control = L.control({ position: "bottomleft" });
        control.onAdd = function () {
            var div = L.DomUtil.create("div", "heat-control");
            L.DomEvent.disableClickPropagation(div);
            L.DomEvent.disableScrollPropagation(div);
            return div;
        };
        control.addTo(map);
    }

    function renderControl() {
        if (!control || !layer) { return; }
        var html = '<label class="heat-switch"><input type="checkbox" id="heat-on"' + (on ? " checked" : "") + '> ' + escapeHtml(layer.title) + '</label>';
        if (on) {
            if (layers.length > 1) {
                html += '<select id="heat-layer" class="heat-select" aria-label="Year">';
                $.each(layers, function (i, l) {
                    html += '<option value="' + escapeHtml(l.id) + '"' + (l === layer ? " selected" : "") + '>' + escapeHtml(l.month) + '</option>';
                });
                html += '</select>';
            } else {
                html += '<div class="heat-month">' + escapeHtml(layer.month) + '</div>';
            }
            html += '<ul class="heat-legend">';
            for (var i = layer.classes.length - 1; i >= 0; i--) {
                var c = layer.classes[i];
                html += '<li><span class="heat-legend-row"><i style="background:' + escapeHtml(c.colour) + '"></i><span>' + escapeHtml(classText(layer, i)) + '</span></span></li>';
            }
            html += '</ul>';
        }
        $(control.getContainer()).html(html);
    }

    $(document).on("change", "#heat-on", function () { toggle(this.checked); });
    $(document).on("change", "#heat-layer", function () { selectLayer(Number($(this).val())); });
    $(document).on("click", ".heat-open-slum", function (e) {
        e.preventDefault();
        map.closePopup();
        if (window.AreaSummary) { AreaSummary.go("slum", Number($(this).data("slum-id"))); }
    });

    return {
        init: init, setLevel: setLevel, toggle: toggle, selectLayer: selectLayer, filterClass: filterClass,
        setOpacity: setOpacity, setShowNames: setShowNames, focusSlum: focusSlum,
        isOn: function () { return on; },
        layerId: function () { return layer ? layer.id : null; },
        onlyClass: function () { return only; },
        opacity: function () { return opacityValue; },
        showNames: function () { return names; }
    };
}());
