/*
 * city_wise_map.js
 * Parses and displays: Admin Ward, Electoral Ward, Slum,
 * Component/Filter/Sponsor, and RIM data.
 
 */

/* ── Global state ─────────────────────────────────────────────────────────── */
var WARDLEVEL = ["AdministrativeWard", "ElectoralWard", "Slum"];

var parse_data = {};
var map = null;
var arr_poly_disp = [];
var legends = [];
var city = null;
var objBreadcrumb = null;
var houses = null;

/* Component/filter variables */
var zindex = 0;
var global_slum_id = 0;
var lst_sponsor = [];
var parse_component = {};
var globalJsonData = {};
var currentSlumComponentData = {};

/* In-flight /component/get-ward-wise-data/ request, started in slum_data_fetch
   and consumed by initWardBreakdownPanel. */
var _wardPrefetch = null;

/*
 * Geometry hydration.
 *
 * /component/get_component/<id>?geom=panel omits the map geometry of large
 * layers, so the panel renders from ~0.6 MB instead of ~11 MB. Those layers
 * arrive here afterwards, one request per layer, and are merged back into
 * currentSlumComponentData. Nothing is lost: the geometry is byte-identical to
 * what the full endpoint returns, just delivered behind the panel.
 *
 * Anything that needs a layer's geometry calls whenLayerReady(name) and acts in
 * the callback, so no feature breaks while hydration is still in flight.
 */
var GEOMETRY_CONCURRENCY = 2;

var _geom = {
    slumId: null,
    pending: {},   /* layer name -> {promise, resolve} */
    loaded: {},    /* layer name -> true once merged   */
    queue: [],
    active: 0
};

/* Locate an item entry by name, whichever section it lives in. */
function _findComponentEntry(layerName) {
    var found = null;
    $.each(currentSlumComponentData || {}, function (_, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            if (itemName === layerName) { found = itemData; return false; }
        });
        if (found) { return false; }
    });
    return found;
}

/*
 * Resolves once `layerName` has its geometry. Already-present layers resolve
 * synchronously on the next tick; a deferred layer is promoted to the front of
 * the queue so an explicit request is served before background prefetching.
 */
function whenLayerReady(layerName) {
    var entry = _findComponentEntry(layerName);

    if (!entry || !entry.geometry_deferred || _geom.loaded[layerName]) {
        return Promise.resolve(entry);
    }

    if (!_geom.pending[layerName]) {
        _geomTrack(layerName);
    }

    var idx = _geom.queue.indexOf(layerName);
    if (idx > 0) {
        _geom.queue.splice(idx, 1);
        _geom.queue.unshift(layerName);
    }
    _geomPump();

    return _geom.pending[layerName].promise;
}

function _geomTrack(layerName) {
    var resolve;
    var promise = new Promise(function (res) { resolve = res; });
    _geom.pending[layerName] = { promise: promise, resolve: resolve };
    if (_geom.queue.indexOf(layerName) === -1) { _geom.queue.push(layerName); }
}

/*
 * Queue every deferred layer for this slum. Structure goes first because the
 * `houses` lookup is built from it, and household search, the timeline
 * highlighter and every Filter/Sponsor layer resolve through `houses`.
 * The rest follow largest-first, so the heavy layers are in hand early.
 */
function initGeometryHydration(slumId, componentData) {
    _geom = { slumId: String(slumId), pending: {}, loaded: {}, queue: [], active: 0 };

    var deferred = [];
    $.each(componentData || {}, function (_, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            if (itemData && itemData.geometry_deferred) {
                deferred.push({ name: itemName, count: itemData.child_count || 0 });
            }
        });
    });

    deferred.sort(function (a, b) {
        if (_isStructureLayerName(a.name) !== _isStructureLayerName(b.name)) {
            return _isStructureLayerName(a.name) ? -1 : 1;
        }
        return b.count - a.count;
    });

    deferred.forEach(function (layer) { _geomTrack(layer.name); });
    _geomPump();
}

function _isStructureLayerName(name) {
    var n = String(name || "").toLowerCase();
    return n === "structure" || n === "housebaselayer" || n === "house base layer";
}

function _geomPump() {
    while (_geom.active < GEOMETRY_CONCURRENCY && _geom.queue.length > 0) {
        _geomFetch(_geom.queue.shift());
    }
}

function _geomFetch(layerName) {
    var slumId = _geom.slumId;
    _geom.active++;

    fetch("/component/get_component_geometry/" + encodeURIComponent(slumId) +
          "?layers=" + encodeURIComponent(layerName))
        .then(function (res) { return res.json(); })
        .then(function (data) {
            /* Ignore a response for a slum the user has already navigated away from. */
            if (String(_geom.slumId) !== String(slumId)) { return; }
            _geomMerge(layerName, (data && data[layerName]) || []);
        })
        .catch(function (err) {
            if (String(_geom.slumId) !== String(slumId)) { return; }
            console.warn("Geometry load failed for layer " + layerName + ":", err);
            /* Resolve anyway so awaiting callers are never left hanging. */
            _geomResolve(layerName);
        })
        .then(function () {
            if (String(_geom.slumId) !== String(slumId)) { return; }
            _geom.active--;
            _geomPump();
        });
}

function _geomMerge(layerName, child) {
    var entry = _findComponentEntry(layerName);
    if (!entry) { _geomResolve(layerName); return; }

    entry.child = child;
    delete entry.geometry_deferred;
    _geom.loaded[layerName] = true;

    /* Rebuild the layer object so its next show() materialises the real
       geometry rather than the empty placeholder it was created with. */
    if (parse_component[layerName]) {
        parse_component[layerName].child = child;
    }

    if (_isStructureLayerName(layerName)) {
        _populateHousesFrom(child);
        setHouseholdSearchEnabled(true);
        renderKMLDownloadButton();
        if (canView3D) { render3DViewToggle(false); }
    }

    /* If the user ticked this layer while it was still loading, draw it now. */
    var checkbox = $("[name=chk1]").filter(function () { return $(this).val() === layerName; });
    if (checkbox.length && checkbox.is(":checked")) {
        _showCheckedLayer(layerName);
    }

    if (canView3D) { refresh3DLayers(); }
    _geomResolve(layerName);
}

function _geomResolve(layerName) {
    if (_geom.pending[layerName]) {
        _geom.pending[layerName].resolve(_findComponentEntry(layerName));
    }
}

/* Draw a ticked layer, honouring an active ward selection. */
function _showCheckedLayer(layerName) {
    if (_wb.activeWardId) {
        _showComponentForActiveWard(layerName);
    } else if (parse_component[layerName]) {
        parse_component[layerName].show();
    }
}

function _populateHousesFrom(child) {
    for (var i = 0; i < (child || []).length; i++) {
        var item = child[i];
        if (!item || !item.shape) { continue; }
        item.shape["properties"] = { name: item.housenumber };
        houses[item.housenumber] = item.shape;
    }
}

/* Marks a single filter row as awaiting its geometry. */
function _setRowLoading(layerName, loading) {
    var row = $("[name=chk1]").filter(function () { return $(this).val() === layerName; })
        .closest(".wb-filter-row");
    if (!row.length) { return; }
    row.find(".wb-row-spinner").remove();
    if (loading) {
        row.find(".wb-filter-label").after('<span class="wb-row-spinner">&nbsp;\u2026</span>');
    }
}

/* Household search depends on `houses`, which is built from the Structure
   geometry, so the input stays disabled until that layer lands. */
function setHouseholdSearchEnabled(enabled) {
    var input = document.getElementById("household-search-input");
    var note = document.getElementById("household-search-loading");
    if (input) {
        input.disabled = !enabled;
        input.placeholder = enabled
            ? "Search household number..."
            : "Loading household data...";
    }
    if (note) { note.style.display = enabled ? "none" : "block"; }
}

/* LRU of parsed /component/get_component/ payloads so revisiting a slum skips
   the transfer and the JSON.parse. Payloads reach ~10 MB, hence the tight cap. */
var SLUM_CACHE_MAX = 2;
var _slumCache = { order: [], data: {} };

function _slumCacheGet(slumId) {
    var key = String(slumId);
    var entry = _slumCache.data[key];
    if (!entry) { return null; }
    _slumCache.order.splice(_slumCache.order.indexOf(key), 1);
    _slumCache.order.push(key);
    return entry;
}

function _slumCachePut(slumId, payload) {
    var key = String(slumId);
    if (!_slumCache.data[key]) { _slumCache.order.push(key); }
    _slumCache.data[key] = payload;
    while (_slumCache.order.length > SLUM_CACHE_MAX) {
        delete _slumCache.data[_slumCache.order.shift()];
    }
}

function _slumCacheEvict(slumId) {
    var key = String(slumId);
    var idx = _slumCache.order.indexOf(key);
    if (idx !== -1) { _slumCache.order.splice(idx, 1); }
    delete _slumCache.data[key];
}

var modelsection = {
    "General": "General information",
    "Toilet": "Status of sanitation (pre SBM)",
    "Water": "Type of water connection",
    "Waste": "Facility of solid waste collection",
    "Drainage": "Drainage/open gutter information",
    "Road": "Road & access information",
    "Gutter": "Gutter information"
};

var TYPE_COMPONENT = { C: "Component", S: "Sponsor", F: "Filter" };

/* See the L.Map construction in initMap(). */
var MAP_PREFER_CANVAS = true;

/* GIS export panel is bulky (buttons + CSV/email options), so it's
   collapsed by default; state persists across re-renders since
   renderKMLDownloadButton() rebuilds the DOM each time it's called. */
var _gisExportExpanded = false;

var myCustomColour = "#583470";
var markerHtmlStyles = (
    "background-color:" + myCustomColour + ";width:3rem;height:3rem;display:block;" +
    "left:-1.5rem;top:-1.5rem;position:relative;border-radius:3rem 3rem 0;" +
    "transform:rotate(45deg);border:1px solid #FFFFFF"
);

/* Timeline globals */
var TIMELINE_YEARS = [];
var TIMELINE_DATA = {};
var CURRENT_INDEX = 0;
var legendControl;

/* Slider state */
var _sliderStops = [];
var _currentStopIndex = 0;

/*
 * Timeline highlight colour — set by the API response scope:
 *   scope = 'superuser' or 'sponsor' → pink   (#eb349e)
 *   scope = 'all'                    → yellow (#FFD700)
 * Default to pink; will be overwritten in initToiletTimeline.
 */
var _timelineHighlightColor = "#eb349e";

function _sliderValToStopIndex(val) {
    if (_sliderStops.length <= 1) return 0;
    return Math.round((val / 100) * (_sliderStops.length - 1));
}
function _stopIndexToSliderVal(idx) {
    if (_sliderStops.length <= 1) return 0;
    return Math.round((idx / (_sliderStops.length - 1)) * 100);
}


/* ── Parser ──────────────────────────────────────────────────────────────── */
var Parser = (function () {
    function Parser(index, data) {
        this.index = index;
        this.data = data;
    }

    Parser.prototype.render = function () {
        var wards = {};
        var w_data = {};
        var ward = this.ward_data();
        wards[this.data.name] = { obj: ward };

        if (this.data.content != null) {
            var _this = this;
            legends.push(this.data.name.trim());
            $.each(this.data.content, function (key, value) {
                var objParse = new Parser(_this.index + 1, value);
                $.extend(w_data, objParse.render());
            });
            legends.pop();
            wards[this.data.name]["content"] = w_data;
        }
        return wards;
    };

    Parser.prototype.ward_data = function () {
        var dataval = $.extend({}, this.data);
        delete dataval["content"];
        dataval["type"] = WARDLEVEL[this.index];
        var details = [];
        $.extend(details, legends);
        dataval["legend"] = details || [];
        var WardClass = { AdministrativeWard: AdministrativeWard, ElectoralWard: ElectoralWard, Slum: Slum }[WARDLEVEL[this.index]];
        var ward = new WardClass(dataval);
        ward.setListeners();
        return ward;
    };

    return Parser;
}());


/* ── Map initialisation ──────────────────────────────────────────────────── */
function initMap12() {
    $(".overlay").show();
    var city_id = $("#city_id").val();
    var city_name = $("#city_name").val();

    $.ajax({
        url: "/admin/slummapdisplay/" + city_id + "/",
        type: "GET",
        contenttype: "json",
        success: function (json) {
            var data = json["content"];
            city = new City(city_name);
            $.each(data, function (key, value) {
                var obj_parser = new Parser(0, value);
                $.extend(parse_data, obj_parser.render());
            });
            objBreadcrumb = new Breadcrumbs([]);

            $(document).ready(function () {
                var slumname = $("#slum_name").val();
                if (slumname !== "") {
                    var slum_input = $("#datatable_filter").find("input");
                    slum_input.val(slumname).trigger("keyup");
                    $("#datatable span").get(0).click();
                }
            });

            if (FIT_CITY_BOUNDS.indexOf(city_name) > -1) { showCity(); }
            areaLevelShown("city", Number(city_id));
            $(".overlay").hide();
        }
    });
}

/* Cities whose city view fits their wards to the map (whole zoom levels, so it suits any screen); others open at zoom 12. */
var FIT_CITY_BOUNDS = ["Ichalkaranji"];
var cityCenter = null;

function cityZoom() {
    return 12;
}

function cityBounds() {
    var bounds = null;
    $.each(parse_data, function (name, ward) {
        var b = ward.obj.shape.getBounds();
        bounds = bounds ? bounds.extend(b) : L.latLngBounds(b.getSouthWest(), b.getNorthEast());
    });
    return bounds;
}

/* The city view: fitted to its wards where listed in FIT_CITY_BOUNDS, else the starting centre at zoom 12. */
function showCity() {
    var bounds = FIT_CITY_BOUNDS.indexOf($("#city_name").val()) > -1 ? cityBounds() : null;
    if (bounds && bounds.isValid()) {
        fitWhole(bounds, 18);
    } else {
        map.setView(cityCenter || map.getCenter(), cityZoom());
    }
}

function initMap() {
    var center_data = {
        "Navi Mumbai": new L.LatLng(19.09118307623272, 73.0159571631209),
        "Thane": new L.LatLng(19.215441921044757, 72.98368482425371),
        "Sangli": new L.LatLng(16.850235500492538, 74.60914487360401),
        "Kolhapur": new L.LatLng(16.700800029695312, 74.23729060058895),
        "PCMC": new L.LatLng(18.640083, 73.825560),
        "Pune": new L.LatLng(18.51099762698481, 73.86055464212859),
        "Panvel": new L.LatLng(19.051509, 73.109058),
        "Saharanpur": new L.LatLng(29.96813172, 77.54673382),
        "Pune District": new L.LatLng(18.57054718, 74.07657987),
        "Mohanlalganj City": new L.LatLng(26.66998253, 80.98541311),
        "Nilgiri District": new L.LatLng(11.45878141, 76.64049998),
        "Ichalkaranji": new L.LatLng(16.68767082, 74.47317051),
        "Banthara Town": new L.LatLng(26.68906000, 80.81704000),
        "RamSanehi Ghat Nagar Panchayat": new L.LatLng(26.80700000, 81.52600000),
    };

    var cityName = $("#city_name").val();
    var pos = center_data[cityName] || new L.LatLng(18.640083, 73.825560);
    cityCenter = pos;

    /* Canvas instead of one SVG <path> per feature: a slum's Structure layer can
       be 11k+ polygons. Markers stay in the DOM either way. Set to false to go
       back to SVG if rendering or hover behaviour ever looks wrong. */
    map = new L.Map("map", {
        center: pos,
        zoom: cityZoom(),
        zoomSnap: 0.25,
        markerZoomAnimation: false,
        preferCanvas: MAP_PREFER_CANVAS
    });

    if (["Pune District", "Nilgiri District"].includes(cityName)) {
        map.setZoom(9);
    }

    var mutantLayer = L.gridLayer.googleMutant({ type: "satellite" });
    mutantLayer.addTo(map);
    map.on('layeradd', function (e) {
        if (e.layer._mutant) {
            window._googleMap = e.layer._mutant;
        }
    });
    addLegend(map);
    HeatMap.init();
    initMap12();
}

/* Legend rows in the order shown: [kind, border class, label]. The kind follows the
   slum outline colours in master_map_boundaries.js (Polygon constructor). */
var LEGEND_ROWS = [
    ["associated", "red-border", "Household data available"],
    ["none", "blue-border", "Household data not available"],
    ["in_redevelopment", "orange-border", "In process of slum redevelopment"],
    ["sra", "yellow-border", "Now in Slum redevlopment (Previously surveyed)"]
];
var legendCounts = {};
var legendRefreshPending = false;

function slumLegendKind(data) {
    if (data.current_status === "sra" || data.current_status === "in_redevelopment") { return data.current_status; }
    return data.associated ? "associated" : "none";
}

/* Slums are shown one by one; count once after the batch. */
function scheduleLegendRefresh() {
    if (legendRefreshPending) { return; }
    legendRefreshPending = true;
    setTimeout(refreshLegend, 0);
}

function refreshLegend() {
    legendRefreshPending = false;
    var seen = {};
    legendCounts = {};
    $.each(arr_poly_disp, function (i, poly) {
        if (!poly.legendKind || seen[poly.slumId]) { return; }
        seen[poly.slumId] = true;
        legendCounts[poly.legendKind] = (legendCounts[poly.legendKind] || 0) + 1;
    });
    var div = legendControl && legendControl.getContainer();
    if (div) { renderLegend(div); }
}

/* Count of the slums on the map per row; a row with none is left out. */
function renderLegend(div) {
    var $div = $(div).empty();
    $.each(LEGEND_ROWS, function (i, row) {
        var count = legendCounts[row[0]] || 0;
        if (!count) { return; }
        $("<div class='legend-item'>")
            .append($("<span class='legend-box'>").addClass(row[1]))
            .append($("<span>").text(row[2] + " (" + count + ")"))
            .appendTo($div);
    });
    $div.toggle($div.children().length > 0);
}

function addLegend(map) {
    legendControl = L.control({ position: "topright" });
    legendControl.onAdd = function () {
        var div = L.DomUtil.create("div", "map-legend");
        renderLegend(div);
        return div;
    };
    legendControl.addTo(map);
}

function getQueryParam(param) {
    return new URLSearchParams(window.location.search).get(param);
}

function updateActionButtonRow() {
    var hasFactsheet = $("#factsheet-btn-slot").children().length > 0;
    var hasKml = $("#kml-btn-slot").children().length > 0;

    $("#factsheet-btn-slot").toggle(hasFactsheet);
    $("#kml-btn-slot").toggle(hasKml);
    $("#action-btn-row").css("display", hasFactsheet || hasKml ? "flex" : "none");
}

function clearActionButtons() {
    if (canView3D) { close3DView(); render3DViewToggle(false); }
    $("#factsheet-btn-slot").hide().html("");
    $("#kml-btn-slot").hide().html("");
    updateActionButtonRow();
}

function _getSelectedItemNames() {
    return $("[name=chk1]:checked").map(function () {
        return $(this).val();
    }).get();
}

function _getSelectedSectionNames() {
    var names = [];
    $("[name=grpchk]:checked").each(function () {
        var sectionName = $(this).parent().find("div.panel-collapse").attr("name");
        if (sectionName) {
            names.push(sectionName);
        }
    });
    return names;
}

function readJSONFile(filePath, callback, param1, param2) {
    return fetch(filePath)
        .then(function (r) { return r.json(); })
        .then(function (data) { callback(data, param1, param2); })
        .catch(function (err) { console.error("Error fetching JSON:", err); });
}


/* ── Slum data fetch ─────────────────────────────────────────────────────── */
function slum_data_fetch(slumId) {
    $("#right-panel").addClass("active");
    if (canView3D) { render3DViewToggle(true); }

    /* Clear existing highlight and reset search input when switching slum */
    stopTimelineAutoplay();
    fullResetHouseholdSearch();
    closeZoomList();

    var compochk = $("#compochk");
    compochk.html(
        '<div style="height:300px;width:100%;display:flex;align-items:center;justify-content:center;">' +
        '<div id="loading-img"></div></div>'
    );

    /* Kicked off here rather than after the panel renders. Deliberately not in
       the Promise.all below, which would make the panel wait on it. */
    _wardPrefetch = {
        slumId: String(slumId),
        promise: fetch("/component/get-ward-wise-data/?slum_id=" + encodeURIComponent(String(slumId)))
            .then(function (r) { return r.json(); })
    };
    /* Suppresses an unhandled rejection if this fails before
       initWardBreakdownPanel attaches the real handler. */
    _wardPrefetch.promise.catch(function () { });

    var cachedComponent = _slumCacheGet(slumId);

    Promise.all([
        /* ?geom=panel omits the geometry of large map layers, taking the panel
           payload from ~11 MB to ~0.6 MB. initGeometryHydration() fetches the
           rest immediately afterwards. */
        cachedComponent || $.ajax({
            url: "/component/get_component/" + slumId + "?geom=panel",
            type: "GET",
            contenttype: "json",
            headers: { "Force-Refresh-Flag": "0" }
        }),
        /* Never cached: generate_RIM() deletes each entry's `ctb_name` as it
           builds the header, so a replayed copy loses the toilet-block names. */
        $.ajax({ url: "/component/get_kobo_RIM_data/" + slumId, type: "GET", contenttype: "json" })
    ]).then(function (result) {
        if (!cachedComponent) { _slumCachePut(slumId, result[0]); }
        global_slum_id = slumId;
        var componentData = result[0];
        const skipStatuses = ["inactive", "sra", "road_widening"];
        if (skipStatuses.includes(componentData.status)) {
            $("#filter-container").empty();
            $("#right-panel").addClass("active");
            clearActionButtons();
            $("#household-search-wrapper").hide();
            $("#sponsor-pinned").hide();
            resetWardBreakdownPanel();
            _wardPrefetch = null;
            $("#compochk_refresh").html("");

            $.each(arr_poly_disp, function (k, v) { map.removeLayer(v.shape); });
            arr_poly_disp = [];

            $("#compochk").html(
                '<div style="height:300px;width:100%;display:flex;align-items:center;justify-content:center;">' +
                '<div id="loading-img"></div></div>'
            );

            fetch("/admin/slum-transformation-photos/" + slumId)
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    var photosData = data[String(slumId)];
                    if (!photosData || Object.keys(photosData).length === 0) {
                        $("#compochk").html('<div style="padding:16px;color:#888;font-size:13px;">No transformation photos available.</div>');
                        return;
                    }
                    buildTransformationSlider(slumId, photosData);
                })
                .catch(function () {
                    $("#compochk").html('<div style="padding:16px;color:#888;font-size:13px;">Failed to load photos.</div>');
                });
            return;
        }
        var visible = getQueryParam("mr");
        if (visible === "1") {
            readJSONFile("/admin/translations/?mr=" + visible, generate_filter, slumId, componentData);
        } else {
            generate_filter(globalJsonData, slumId, componentData);
        }

        generate_RIM(result[1]);
    });
}


/* ── RIM modal population ────────────────────────────────────────────────── */
function generate_RIM(result) {
    $("#rim").html("");
    if ("General" in result) {
        try {
            result["General"]["admin_ward"] = objBreadcrumb.val[0];
            result["General"]["slum_name"] = objBreadcrumb.val[2];
        } catch (e) { }
    }

    $.each(result, function (k, v) {
        var modal = $("#myModal").clone();
        var title = modelsection[k] || "";
        if (k === "Toilet" && $("#hide_sbm").val() === "1") {
            title = "Status of sanitation";
        }
        modal.find("#modelhdtext").text(title);
        modal.attr("id", k);

        var spstr = "";
        var commentstr = "";
        spstr += '<table class="table table-striped" style="margin-bottom:0;font-size:12px;">';

        if (v instanceof Array) {
            modal.find("div.modal-dialog").addClass("modal-lg");
            var toilet_header = "<thead><tr><th>&nbsp;</th>";
            var toilet_body = "<tbody>";

            for (var i = 0; i < v.length; i++) {
                if (v[i].hasOwnProperty("ctb_name")) {
                    toilet_header += "<th>" + escapeHtml(v[i]["ctb_name"]) + "</th>";
                    delete v[i]["ctb_name"];
                } else {
                    toilet_header += "<th>CTB" + (i + 1) + "</th>";
                }
            }
            toilet_header += "</tr></thead>";

            if (v.length > 0) {
                var keys_all = [];
                for (var j = 0; j < v.length; j++) {
                    keys_all = keys_all.concat(Object.keys(v[j]));
                }
                var keys_headers = keys_all.filter(function (item, idx) { return keys_all.indexOf(item) === idx; });

                $.each(keys_headers, function (key, val) {
                    toilet_body += '<tr><td style="font-weight:bold;width:200px;">' + escapeHtml(val) + "</td>";
                    for (var i = 0; i < v.length; i++) {
                        toilet_body += "<td>" + escapeHtml(v[i][val] !== undefined ? v[i][val] : "None") + "</td>";
                    }
                    toilet_body += "</tr>";
                });
            } else {
                toilet_body += "<tr><td>No CTB's</td></tr>";
            }

            spstr += toilet_header + toilet_body;
        } else {
            modal.find("div.modal-dialog").removeClass("modal-lg");
            spstr += "<tbody>";
            $.each(v, function (key, val) {
                if (key.indexOf("comment") !== -1 || key.indexOf("Describe") !== -1) {
                    commentstr += '<tr><td colspan=2><label style="font-weight:bold;">' + escapeHtml(key) + ": </label> " + escapeHtml(val) + "</td></tr>";
                } else {
                    spstr += '<tr><td style="font-weight:bold;width:50%;">' + escapeHtml(key) + "</td><td>" + escapeHtml(val) + "</td></tr>";
                }
            });
        }

        spstr += commentstr + "</tbody></table>";
        modal.find("#modelbody").html(spstr);
        $("#rim").append(modal);

        $("div.panel-collapse[name='" + modelsection[k] + "']").prepend(
            '<div name="div_group">&nbsp;&nbsp;&nbsp;' +
            '<span><a style="cursor:pointer;color:darkred;" data-toggle="modal" data-target="#' + k + '">View Tabular Data</a></span>' +
            "</div>"
        );
    });
}


/* ── Filter / right panel generation ────────────────────────────────────── */
function resetComponentSelectionState() {
    var selectedItems = $("#compochk").find("[name=chk1]:checked");

    /* Same burst as checkAllGroup: one click, and one recompute, per item. */
    suspendWardBreakdownCounts();
    try {
        selectedItems.each(function () {
            $(this).click();
        });
    } finally {
        resumeWardBreakdownCounts();
    }

    $.each(arr_poly_disp, function (k, v) {
        if (v && v.shape) {
            map.removeLayer(v.shape);
        }
    });

    arr_poly_disp = [];
}

function generate_filter(globalJsonData, slumId, result) {
    currentSlumComponentData = result || {};

    /* Unticks everything from the outgoing slum, which also drops its layers and
       any ward-scoped copies. Runs first so the ward reset below has nothing
       left to restore. */
    resetComponentSelectionState();

    /* Clears the outgoing slum's ward selection before the incoming slum's
       components are built, so a stale ward cannot scope them. This used to sit
       inside a 600 ms timeout, leaving exactly that window open. */
    if (typeof resetWardBreakdownPanel === "function") {
        resetWardBreakdownPanel();
    }

    /* Releases the previous slum's components and any layers they materialised. */
    parse_component = {};

    /* Household-shape lookup, rebuilt per slum below. */
    houses = {};

    /* ---- Refresh button ---- */
    var compochk_refresh = $("#compochk_refresh");

    fetch("/component/can-refresh-section/")
        .then(function (res) { return res.json(); })
        .then(function (data) {
            if (data.can_refresh) {
                compochk_refresh.html(
                    '<div style="position:relative;">' +
                    '<button id="refreshComponents" class="btn btn-primary btn-xs"' +
                    ' style="width:100%;margin-bottom:0;font-size:12px;border-radius:4px;padding:4px 8px;">' +
                    "Refresh Components</button>" +
                    '<div class="refresh-confirm-box" id="refreshConfirmBox">' +
                    "<h5>Refresh Components?</h5>" +
                    "<p>Clicking <strong>Yes</strong> will clear cached data and reload fresh from server.</p>" +
                    '<div class="refresh-confirm-actions">' +
                    '<button class="btn btn-default btn-xs" id="refreshConfirmNo">Cancel</button>' +
                    '<button class="btn btn-primary btn-xs" id="refreshConfirmYes">Yes, Refresh</button>' +
                    "</div></div></div>"
                );
            } else {
                compochk_refresh.html("");
            }
        })
        .catch(function () { compochk_refresh.html(""); });

    /* ---- Build component panel ---- */
    var compochk = $("#compochk");
    var counter = 0;
    var panel_component = "";

    $.each(result, function (k, v) {
        counter++;
        var label = Object.keys(globalJsonData).length > 0 ? globalJsonData[k] : k;

        // Display-only title override for slums 1971/1972/2023 and the
        // HIDE_SBM_CITY_IDS cities (#hide_sbm): drop the "(pre SBM)" qualifier
        // from the accordion header. `k` itself (used for grouping, the
        // panel-collapse `name` attribute, and the RIM modal's
        // `modelsection["Toilet"]` lookup in generate_RIM) is left untouched
        // so those matches keep working.
        if (k === "Status of sanitation (pre SBM)" &&
            (["1971", "1972", "2023"].indexOf(String(slumId)) !== -1 || $("#hide_sbm").val() === "1")) {
            label = "Status of sanitation";
        }

        panel_component +=
            '<div name="div_group" class="panel panel-default panel-heading">' +
            '<input class="chk" name="grpchk" type="checkbox">' +
            '&nbsp;&nbsp;<a name="chk_group" data-toggle="collapse" data-parent="#compochk" href="#' + counter + '">' +
            "<b><span>" + escapeHtml(label) + "</span></b></a><br>";

        panel_component += '<div id="' + counter + '" class="panel-collapse collapse" name="' + escapeHtml(k) + '">';

        $.each(v, function (k1, v1) {
            var chkcolor = v1["blob"]["polycolor"];
            var chkstripes = stripeSpec(v1["blob"]);
            var chkstripe_css = chkstripes ? "background-image:" + stripeCssBackground(chkstripes) + ";" : "";
            var inner_label = Object.keys(globalJsonData).length > 0 ? globalJsonData[k1] : k1;
            var metric = v1["metric"];
            /* _entryFeatureCount, not child.length: a deferred layer has an
               empty child until its geometry arrives, but child_count is
               already correct, so the badge never shows a wrong number. */
            var child_length = metric
                ? (metric.unit === "count" ? metric.value : metric.value + " " + metric.unit)
                : _entryFeatureCount(v1);
            var icon = v1["icon"] || "";
            var show_metric = v1["show_metric"] !== false;

            panel_component +=
                '<div name="div_group" class="wb-filter-row">&nbsp;&nbsp;&nbsp;' +
                '<input name="chk1" class="chk"' +
                ' style="background:' + escapeHtml(chkcolor) + ';background-color:' + escapeHtml(chkcolor) + ';' + escapeHtml(chkstripe_css) + '"' +
                ' selection="' + escapeHtml(k) + '"' +
                ' data-section-name="' + escapeHtml(k) + '"' +
                ' component_type="' + escapeHtml(v1["type"]) + '"' +
                ' data-filter-name="' + escapeHtml(k1) + '"' +
                ' type="checkbox" value="' + escapeHtml(k1) + '">' +
                '<a class="wb-filter-label">&nbsp;' + escapeHtml(inner_label) + '</a>&nbsp;' +
                (show_metric
                    ? '<span class="wb-item-count" data-item-name="' + escapeHtml(k1) + '"' +
                      ' data-section-name="' + escapeHtml(k) + '"' +
                      ' data-item-type="' + escapeHtml(v1["type"]) + '"' +
                      ' data-total-count="' + escapeHtml(child_length) + '">(' + escapeHtml(child_length) + ')</span>'
                    : '') +
                (v1["show_zoom_list"] && v1["type"] === "C"
                    ? ' <button type="button" class="wb-icon-btn wb-zoom-list-btn" data-item-name="' + escapeHtml(k1) + '"' +
                      ' title="Go to location">' + ICON_LOCATION + '</button>'
                    : '') +
                (icon ? ' <img src="' + escapeHtml(icon) + '">' : '') +
                '</div>';

            /* Both need the `properties` tag so onEachFeature binds the right
               popup, but only Structure belongs in `houses`: ward ids (1..15)
               and household numbers (1, 10, 100...) share a key space, so wards
               would shadow real households. */
            if (k1 === "Structure" || k1 === "Admin Ward Area") {
                var isAdminWardArea = (k1 === "Admin Ward Area");
                $.each(v1["child"], function (k2, v2) {
                    v2.shape["properties"] = { name: v2.housenumber };
                    if (isAdminWardArea) {
                        v2.shape.properties["Level"] = "Admin";
                    } else {
                        houses[v2.housenumber] = v2.shape;
                    }
                });
            }

            var ComponentClass = { Component: Component, Sponsor: Sponsor, Filter: Filter }[TYPE_COMPONENT[v1.type]];
            parse_component[k1] = new ComponentClass(v1);
        });

        panel_component += "</div></div>";
    });

    compochk.html(panel_component);
    renderKMLDownloadButton();
    if (canView3D) { render3DViewToggle(_hasDeferredStructure()); }

    /* Previously staggered over timeouts that waited on nothing. Order still
       matters: pinSponsorToBottom() clones the Sponsor accordion, and jQuery's
       clone() drops a checkbox's runtime `checked` property, so nothing that
       ticks a sponsor box may run before it. */
    initHouseholdSearch();
    autoSelectBoundaryCheckbox();
    pinSponsorToBottom(slumId);
    initWardBreakdownPanel(slumId);

    /* Panel is now usable; pull the deferred geometry in behind it. */
    setHouseholdSearchEnabled(!_hasDeferredStructure());
    initGeometryHydration(slumId, result);
}


/* True when the Structure layer's geometry has not arrived yet, meaning the
   `houses` lookup is still empty. */
function _hasDeferredStructure() {
    var deferred = false;
    $.each(currentSlumComponentData || {}, function (_, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            if (_isStructureLayerName(itemName) && itemData && itemData.geometry_deferred) {
                deferred = true;
                return false;
            }
        });
        if (deferred) { return false; }
    });
    return deferred;
}


function autoSelectBoundaryCheckbox() {
    var autoSelect = null;
    $("[name=chk1]").each(function () {
        var val = $(this).val();
        if (val === "Town boundary" || val === "Slum boundary") {
            autoSelect = $(this);
            return false;
        }
    });
    if (autoSelect && !autoSelect.is(":checked")) { autoSelect.click(); }
}


/* ── Checkbox event handlers ─────────────────────────────────────────────── */
function _materialIcon(path) {
    return '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="' + path + '"/></svg>';
}

var ICON_LOCATION = _materialIcon("M12 2C8.13 2 5 5.13 5 9c0 5.25 7 13 7 13s7-7.75 7-13c0-3.87-3.13-7-7-7zm0 9.5a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5z");
var ICON_PREV = _materialIcon("M15.41 7.41 14 6l-6 6 6 6 1.41-1.41L10.83 12z");
var ICON_NEXT = _materialIcon("M10 6 8.59 7.41 13.17 12l-4.58 4.59L10 18l6-6z");

var _zoomList = null;

$(document).on("click", ".wb-zoom-list-btn", function (e) {
    e.preventDefault();
    e.stopPropagation();
    showZoomList(this);
});

document.addEventListener("scroll", function (e) {
    if (!$(e.target).closest("#wb-zoom-list").length) { closeZoomList(); }
}, true);

function closeZoomList() {
    $("#wb-zoom-list").remove();
    _zoomList = null;
}

function endZoomList() {
    var restoreView = _zoomList && _zoomList.restoreView;
    closeZoomList();
    clearHouseholdHighlight();
    if (restoreView) { map.setView(restoreView.center, restoreView.zoom); }
}

function showZoomList(button) {
    var layerName = $(button).attr("data-item-name");
    closeZoomList();

    var box = $(
        '<div id="wb-zoom-list" class="wb-zoom-list">' +
        '<div class="wb-zoom-list-head"><span></span><button type="button" class="close" title="Close and go back to the slum">&times;</button></div>' +
        '<div class="wb-zoom-list-body">Loading…</div>' +
        '<div class="wb-zoom-list-nav" style="display:none;">' +
        '<button type="button" class="wb-icon-btn" data-step="-1" title="Previous location">' + ICON_PREV + '</button>' +
        '<span></span>' +
        '<button type="button" class="wb-icon-btn" data-step="1" title="Next location">' + ICON_NEXT + '</button>' +
        '</div>' +
        '</div>'
    );
    box.find(".wb-zoom-list-head span").text(layerName);
    box.find(".close").on("click", endZoomList);
    box.find(".wb-zoom-list-nav button").on("click", function () {
        if (!_zoomList || !_zoomList.items.length) { return; }
        var count = _zoomList.items.length;
        var next = _zoomList.index < 0 ? 0 : _zoomList.index + Number($(this).attr("data-step"));
        selectZoomItem((next + count) % count);
    });
    $("body").append(box);
    positionZoomList(box, button);

    var state = { layerName: layerName, items: [], index: -1, restoreView: null, box: box };
    _zoomList = state;

    whenLayerReady(layerName).then(function (entry) {
        if (_zoomList !== state) { return; }
        state.items = ((entry && entry.child) || []).filter(function (item) { return item && item.shape; });
        var body = box.find(".wb-zoom-list-body").empty();
        if (!state.items.length) {
            body.text("Nothing to show.");
            return;
        }
        state.items.forEach(function (item, i) {
            $('<a href="#"></a>').text(layerName + " " + (i + 1)).on("click", function (ev) {
                ev.preventDefault();
                selectZoomItem(i);
            }).appendTo(body);
        });
        box.find(".wb-zoom-list-nav").show();
        updateZoomListCounter();
        positionZoomList(box, button);
    });
}

function selectZoomItem(index) {
    var state = _zoomList;
    if (!state.restoreView) {
        state.restoreView = { center: map.getCenter(), zoom: map.getZoom() };
    }
    state.index = index;

    var body = state.box.find(".wb-zoom-list-body");
    var link = body.find("a").removeClass("active").eq(index).addClass("active")[0];
    if (link.offsetTop < body.scrollTop()) {
        body.scrollTop(link.offsetTop);
    } else if (link.offsetTop + link.offsetHeight > body.scrollTop() + body.innerHeight()) {
        body.scrollTop(link.offsetTop + link.offsetHeight - body.innerHeight());
    }
    updateZoomListCounter();
    zoomToFeature(state.layerName, state.layerName + " " + (index + 1), state.items[index].shape);
}

function updateZoomListCounter() {
    var state = _zoomList;
    state.box.find(".wb-zoom-list-nav span").text((state.index < 0 ? "–" : state.index + 1) + " / " + state.items.length);
}

function positionZoomList(box, button) {
    var row = $(button).closest(".wb-filter-row");
    var offset = row.offset();
    var top = offset.top - box.outerHeight() - 4;
    if (top < $(window).scrollTop()) { top = offset.top + row.outerHeight() + 4; }
    box.css({ top: top, left: offset.left, width: row.outerWidth() });
}

function zoomToFeature(layerName, label, shape) {
    var box = $("[name=chk1]").filter(function () { return this.value === layerName; });
    if (box.length && !box.is(":checked")) { box.click(); }

    clearHouseholdHighlight();
    var highlight = L.geoJson(shape, {
        style: { color: "#FFD700", weight: 2, opacity: 1, fill: false },
        onEachFeature: function (feature, layer) { layer.bindPopup(escapeHtml(label), { autoPan: false, offset: [0, -6] }); }
    }).addTo(map);
    window._householdHighlight = highlight;

    var bounds = highlight.getBounds();
    if (!bounds.isValid()) { return; }
    // Whole zoom levels only: the Google layer leaves fractional zooms grey.
    map.setView(bounds.getCenter(), Math.min(20, Math.floor(map.getBoundsZoom(bounds))));
    var top = L.latLng(bounds.getNorth(), bounds.getCenter().lng);
    highlight.eachLayer(function (layer) { layer.openPopup(top); });
}

function checkSingleGroup(singlechk) {
    $.each(arr_poly_disp, function (k, v) { map.removeLayer(v.shape); });

    var chkchild = $(singlechk).val();
    if ($(singlechk).is(":checked")) {
        var entry = _findComponentEntry(chkchild);
        if (entry && entry.geometry_deferred) {
            /* Geometry still in flight. Promote this layer to the front of the
               queue and mark just this row as busy; _geomMerge draws it as soon
               as it lands, so the rest of the panel stays responsive. */
            _setRowLoading(chkchild, true);
            whenLayerReady(chkchild).then(function () { _setRowLoading(chkchild, false); });
        } else {
            _showCheckedLayer(chkchild);
        }
    } else {
        parse_component[chkchild].hide();
        // Also remove any ward-scoped layer we added
        if (_wb.activeWardId && window._wardScopedLayers && window._wardScopedLayers[chkchild]) {
            map.removeLayer(window._wardScopedLayers[chkchild]);
            delete window._wardScopedLayers[chkchild];
        }
    }

    var flag = $(singlechk).parent().parent().parent().find("[name=chk1]:checked").length > 0;
    $(singlechk).parent().parent().parent().find("[name=grpchk]")[0].checked = flag;
    refreshWardBreakdownCounts();
}

function checkAllGroup(grpchk) {
    /* Each child click would otherwise recompute every count in the panel. */
    suspendWardBreakdownCounts();
    try {
        if ($(grpchk).is(":checked")) {
            $(grpchk).parent().find("[name=chk1]:not(:checked)").click();
            if ($(grpchk).parent().find("div.in").length === 0) {
                $(grpchk).parent().find("a[name=chk_group]").click();
            }
        } else {
            $(grpchk).parent().find("[name=chk1]:checked").click();
            if ($(grpchk).parent().find("div.in").length > 0) {
                $(grpchk).parent().find("a[name=chk_group]").click();
            }
        }
    } finally {
        resumeWardBreakdownCounts();
    }
    refreshWardBreakdownCounts();
}


/* ── Household search ────────────────────────────────────────────────────── */
function initHouseholdSearch() {
    /* Hide slum polygons while in component view */
    $.each(arr_poly_disp, function (k, v) {
        if (v.type === "Slum") { map.removeLayer(v.shape); }
    });

    var wrapper = document.getElementById("household-search-wrapper");
    if (!wrapper) return;
    wrapper.style.display = "block";

    var oldInput = document.getElementById("household-search-input");
    var dropdown = document.getElementById("household-search-dropdown");
    if (!oldInput || !dropdown) return;

    var searchInput = document.createElement("input");
    searchInput.type = "text";
    searchInput.id = "household-search-input";
    searchInput.placeholder = "Search household number...";
    searchInput.autocomplete = "off";
    searchInput.style.cssText = "width:100%;padding:6px 10px;border:1px solid #ccc;" +
        "border-radius:4px;font-size:13px;box-sizing:border-box;color:#000;background:#fff;outline:none;";
    oldInput.parentNode.replaceChild(searchInput, oldInput);

    searchInput.addEventListener("input", function () {
        if (window._householdHighlight) {
            window._householdHighlight.closePopup();
            map.removeLayer(window._householdHighlight);
            window._householdHighlight = null;
        }

        var query = this.value.trim().toLowerCase();
        dropdown.innerHTML = "";

        if (!query || !houses || Object.keys(houses).length === 0) {
            dropdown.style.display = "none";
            return;
        }

        var matches = Object.keys(houses)
            .filter(function (h) { return String(h).toLowerCase().indexOf(query) !== -1; })
            .sort(function (a, b) { return String(a).localeCompare(String(b), undefined, { numeric: true }); });

        if (matches.length === 0) { dropdown.style.display = "none"; return; }

        matches.forEach(function (houseNo) {
            var item = document.createElement("div");
            item.textContent = "House: " + houseNo;
            item.style.cssText = "padding:8px 12px;cursor:pointer;font-size:13px;border-bottom:1px solid #eee;";
            item.addEventListener("mouseenter", function () { this.style.background = "#f0f4ff"; });
            item.addEventListener("mouseleave", function () { this.style.background = "white"; });
            item.addEventListener("click", function () {
                searchInput.value = houseNo;
                dropdown.style.display = "none";
                focusHouseOnMap(String(houseNo));
            });
            dropdown.appendChild(item);
        });
        dropdown.style.display = "block";
    });

    document.removeEventListener("click", window._householdOutsideClick);
    window._householdOutsideClick = function (e) {
        if (!searchInput.contains(e.target) && !dropdown.contains(e.target)) {
            dropdown.style.display = "none";
        }
    };
    document.addEventListener("click", window._householdOutsideClick);

    searchInput.addEventListener("keydown", function (e) {
        if (e.key === "Enter") {
            var query = this.value.trim();
            if (query) { dropdown.style.display = "none"; focusHouseOnMap(String(query)); }
        }
    });
}

function focusHouseOnMap(houseNo) {
    var shape = houses[houseNo] || houses[parseInt(houseNo)] || houses[String(houseNo)];
    if (!houses || !shape) { alert("House number " + houseNo + " not found."); return; }

    try {
        if (window._householdHighlight) {
            window._householdHighlight.closePopup();
            map.removeLayer(window._householdHighlight);
            window._householdHighlight = null;
        }
        if (window._householdHighlightTimer) {
            clearTimeout(window._householdHighlightTimer);
            window._householdHighlightTimer = null;
        }

        var highlightLayer = L.geoJson(shape, {
            style: { color: "#FFD700", weight: 4, opacity: 1, fillColor: "#FFFF00", fillOpacity: 0.6 },
            onEachFeature: function (feature, layer) {
                layer.bindPopup("House: " + escapeHtml(houseNo), { autoPan: true });
                layer.on("mouseover", function () { this.openPopup(); });
                layer.on("mouseout", function () { this.closePopup(); });
                layer.on("click", function () { household_details(houseNo); });
            }
        });
        highlightLayer.addTo(map);
        window._householdHighlight = highlightLayer;
        highlightLayer.eachLayer(function (layer) { layer.openPopup(); });

        var bounds = highlightLayer.getBounds();
        if (bounds.isValid()) {
            map.fitBounds(bounds, { maxZoom: 19, padding: [40, 40] });
        } else {
            var coords = shape.coordinates;
            if (coords) {
                var latlng = shape.type === "Point"
                    ? L.latLng(coords[1], coords[0])
                    : L.latLng(coords[0][0][1], coords[0][0][0]);
                if (latlng) map.setView(latlng, 19);
            }
        }
    } catch (err) {
        console.error("Error focusing house on map:", err);
    }
}

function clearHouseholdHighlight() {
    if (window._householdHighlight) {
        window._householdHighlight.closePopup();
        map.removeLayer(window._householdHighlight);
        window._householdHighlight = null;
    }
    if (window._householdHighlightTimer) {
        clearTimeout(window._householdHighlightTimer);
        window._householdHighlightTimer = null;
    }
    var dd = document.getElementById("household-search-dropdown");
    if (dd) dd.style.display = "none";
}

function fullResetHouseholdSearch() {
    resetWardBreakdownPanel();
    clearHouseholdHighlight();
    var si = document.getElementById("household-search-input");
    if (si) si.value = "";
}


/* Feature count for an item, whether or not its geometry has arrived. */
function _entryFeatureCount(entry) {
    if (!entry) { return 0; }
    if (entry.child && entry.child.length) { return entry.child.length; }
    return entry.child_count || 0;
}

function _findStructureEntry() {
    var structureEntry = null;

    $.each(currentSlumComponentData || {}, function (_, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            if (!itemData || itemData.type !== "C") return;

            var normalizedName = String(itemName || "").toLowerCase();
            if (
                normalizedName === "structure" ||
                normalizedName === "housebaselayer" ||
                normalizedName === "house base layer"
            ) {
                structureEntry = itemData;
                return false;
            }

            if (!structureEntry && itemData.geometry_deferred && itemData.child_count) {
                structureEntry = itemData;
            } else if (!structureEntry && itemData.child && itemData.child.length &&
                       itemData.child[0].housenumber !== undefined) {
                structureEntry = itemData;
            }
        });

        if (structureEntry) return false;
    });

    return structureEntry;
}

function _collectSelectedHouseNumbers() {
    var householdMap = {};
    var selectedLabels = _getSelectedItemNames();
    var selectedSections = _getSelectedSectionNames();

    $.each(currentSlumComponentData || {}, function (sectionName, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            var sectionSelected = selectedSections.indexOf(sectionName) !== -1;
            var itemSelected = selectedLabels.indexOf(itemName) !== -1;

            if ((!sectionSelected && !itemSelected) || !itemData || itemData.type === "C") {
                return;
            }

            $.each(itemData.child || [], function (_, houseNo) {
                if (houseNo !== undefined && houseNo !== null && String(houseNo).trim() !== "") {
                    householdMap[String(houseNo).split(".")[0].trim()] = true;
                }
            });
        });
    });

    return Object.keys(householdMap).sort(function (a, b) {
        return String(a).localeCompare(String(b), undefined, { numeric: true });
    });
}

function _getStructureStyle() {
    var structureEntry = _findStructureEntry();
    if (!structureEntry || !structureEntry.blob) return {};

    return {
        name: structureEntry.name || "Structure",
        polycolor: structureEntry.blob.polycolor || "#FFA3A3",
        linecolor: structureEntry.blob.linecolor || "#ff0000",
        linewidth: structureEntry.blob.linewidth || 1,
        fillflag: structureEntry.blob.fillflag !== false
    };
}

function _buildHouseholdStyleMap() {
    var styleMap = {};
    var selectedLabels = _getSelectedItemNames();
    var selectedSections = _getSelectedSectionNames();

    $.each(currentSlumComponentData || {}, function (sectionName, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            var sectionSelected = selectedSections.indexOf(sectionName) !== -1;
            var itemSelected = selectedLabels.indexOf(itemName) !== -1;

            if ((!sectionSelected && !itemSelected) || !itemData || itemData.type === "C") {
                return;
            }

            $.each(itemData.child || [], function (_, houseNo) {
                var key = String(houseNo).split(".")[0].trim();
                if (!key || styleMap[key]) return;

                styleMap[key] = {
                    name: itemName,
                    polycolor: itemData.blob && itemData.blob.polycolor ? itemData.blob.polycolor : "#FFA3A3",
                    linecolor: itemData.blob && itemData.blob.linecolor ? itemData.blob.linecolor : "#ff0000",
                    linewidth: itemData.blob && itemData.blob.linewidth ? itemData.blob.linewidth : 1,
                    fillflag: !(itemData.blob && itemData.blob.fillflag === false)
                };
            });
        });
    });

    return styleMap;
}

function _cloneShape(shape) {
    return JSON.parse(JSON.stringify(shape));
}

function _selectedLayerEntries() {
    var entries = [];
    var addedNames = {};
    var selectedItems = _getSelectedItemNames();
    var selectedSections = _getSelectedSectionNames();

    $.each(currentSlumComponentData || {}, function (sectionName, sectionItems) {
        $.each(sectionItems || {}, function (itemName, itemData) {
            var sectionSelected = selectedSections.indexOf(sectionName) !== -1;
            var itemSelected = selectedItems.indexOf(itemName) !== -1;

            if ((!sectionSelected && !itemSelected) || !itemData || addedNames[itemName]) {
                return;
            }

            addedNames[itemName] = true;
            entries.push({
                section_name: sectionName,
                item_name: itemName,
                item_data: itemData
            });
        });
    });

    return entries;
}

function _buildExportSelection() {
    var selection = [];
    var selectedEntries = _selectedLayerEntries();

    $.each(selectedEntries, function (_, entry) {
        var itemData = entry.item_data || {};
        selection.push({
            metadata_name: entry.item_name,
            section_name: entry.section_name,
            metadata_type: itemData.type || "",
            style: {
                name: entry.item_name,
                polycolor: itemData.blob && itemData.blob.polycolor ? itemData.blob.polycolor : "#FFA3A3",
                linecolor: itemData.blob && itemData.blob.linecolor ? itemData.blob.linecolor : "#ff0000",
                linewidth: itemData.blob && itemData.blob.linewidth ? itemData.blob.linewidth : 1,
                fillflag: !(itemData.blob && itemData.blob.fillflag === false)
            }
        });
    });

    return selection;
}

function renderKMLDownloadButton() {
    if (typeof canGISExport !== "undefined" && !canGISExport) {
        $("#kml-btn-slot").hide().html("");
        updateActionButtonRow();
        return;
    }

    /* child_count is authoritative: with ?geom=panel the Structure geometry
       arrives later, so `child` is briefly empty and testing it would hide the
       GIS Export button permanently. */
    var structureEntry = _findStructureEntry();
    if (!structureEntry || !_entryFeatureCount(structureEntry)) {
        $("#kml-btn-slot").hide().html("");
        updateActionButtonRow();
        return;
    }
    $("#kml-btn-slot").html(
        "<button type='button' class='collapsible-toggle' id='gisExportToggleBtn'>" +
        "<span class='collapsible-toggle__caret" + (_gisExportExpanded ? " is-open" : "") + "'>&#9656;</span>" +
        "GIS Export Options" +
        "</button>" +
        "<div class='collapsible-toggle__body' id='gisExportBody' style='display:" + (_gisExportExpanded ? "block" : "none") + ";'>" +

        "<div class='gis-action-grid'>" +
        "<button id='downloadKMLBtn' class='action-btn secondary-action-btn'>Download KML</button>" +

        "<button id='downloadShapeBtn' " +
        "class='action-btn secondary-action-btn disabled-action-btn' " +
        "disabled " +
        "title='SHP export will be available in the upcoming revamp'>" +
        "Download SHP (Coming Soon)" +
        "</button>" +

        "</div>" +

        "<div class='gis-export-options'>" +

        "<label class='gis-export-checkbox' for='includeCsvData'>" +
        "<input type='checkbox' id='includeCsvData'>" +
        "<span class='gis-export-checkbox__text'>" +
        "<span>Include detailed HH/FF CSV data</span>" +
        "<span class='gis-export-checkbox__hint'>Contains all household and factsheet data available. This may take longer.</span>" +
        "</span>" +
        "</label>" +

        "<label class='gis-export-checkbox' for='emailExportData'>" +
        "<input type='checkbox' id='emailExportData'>" +
        "<span class='gis-export-checkbox__text'>" +
        "<span>Email download link for large slums only</span>" +
        "<span class='gis-export-checkbox__hint'>Use this when the export is too heavy for direct download. The file will be generated in the background and emailed to you.</span>" +
        "</span>" +
        "</label>" +

        "<div id='emailExportWrap' style='display:none; margin-top:10px;'>" +
        "<input type='email' id='emailExportAddress' class='form-control' placeholder='Enter your @shelter-associates.org email address'>" +
        "<div class='gis-export-checkbox__hint'>Must be a shelter-associates.org email address.</div>" +
        "</div>" +

        "</div>" +
        "</div>"
    );

    $("#gisExportToggleBtn").on("click", function () {
        _gisExportExpanded = !_gisExportExpanded;
        renderKMLDownloadButton();
    });

    updateActionButtonRow();
}

function triggerGISDownload(exportFormat, buttonSelector) {
    var button = $(buttonSelector);
    if (!global_slum_id) {
        alert("Slum is not selected.");
        return;
    }

    var originalText = button.text();
    var selectedFilters = _getSelectedItemNames();
    var selectedSections = _getSelectedSectionNames();
    var exportSelection = _buildExportSelection();
    var includeCsv = $("#includeCsvData").is(":checked");
    var emailExport = $("#emailExportData").is(":checked");
    var emailAddress = $("#emailExportAddress").val() || "";

    if (!exportSelection.length) {
        alert("Please select at least one layer or section to export.");
        return;
    }

    if (emailExport && !emailAddress.trim().toLowerCase().endsWith("@shelter-associates.org")) {
        alert("Please enter a valid @shelter-associates.org email address for the background export.");
        return;
    }

    button.prop("disabled", true).text(emailExport ? "Queuing export..." : (exportFormat === "shp" ? "Preparing ZIP..." : "Preparing KML..."));

    fetch("/component/export-filtered-kml/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrftoken
        },
        body: JSON.stringify({
            slum_id: global_slum_id,
            selected_filters: selectedFilters,
            selected_sections: selectedSections,
            export_selection: exportSelection,
            include_csv: includeCsv,
            export_format: exportFormat,
            email_export: emailExport,
            email_address: emailAddress
        })
    })
        .then(function (response) {
            if (!response.ok) {
                return response.text().then(function (text) {
                    var message = "Download failed.";
                    try {
                        var data = JSON.parse(text);
                        message = data.error || message;
                    } catch (e) {
                        if (text) {
                            message = text.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim().slice(0, 220) || message;
                        }
                    }
                    throw new Error(message);
                });
            }

            if (emailExport) {
                return response.json().then(function (data) {
                    return { queued: true, message: (data && data.message) || "The export is being generated in the background." };
                });
            }

            var disposition = response.headers.get("Content-Disposition") || "";
            var filenameMatch = disposition.match(/filename=\"?([^"]+)\"?/);
            var filename = filenameMatch ? filenameMatch[1] : "layer-export.zip";

            return response.blob().then(function (blob) {
                return { blob: blob, filename: filename };
            });
        })
        .then(function (result) {
            if (result && result.queued) {
                alert(result.message);
                return;
            }

            var url = window.URL.createObjectURL(result.blob);
            var link = document.createElement("a");
            link.href = url;
            link.download = result.filename;
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            window.URL.revokeObjectURL(url);
        })
        .catch(function (error) {
            alert(error.message || "Download failed.");
        })
        .finally(function () {
            button.prop("disabled", false).text(originalText);
        });
}

$(document).off("click.downloadKML", "#downloadKMLBtn")
    .on("click.downloadKML", "#downloadKMLBtn", function () {
        triggerGISDownload("kml", "#downloadKMLBtn");
    });

$(document).off("click.downloadShape", "#downloadShapeBtn")
    .on("click.downloadShape", "#downloadShapeBtn", function () {
        triggerGISDownload("shp", "#downloadShapeBtn");
    });

$(document).off("change.emailExportData", "#emailExportData")
    .on("change.emailExportData", "#emailExportData", function () {
        if ($(this).is(":checked")) {
            $("#emailExportWrap").show();
        } else {
            $("#emailExportWrap").hide();
        }
    });


/* ── Sponsor pinned section ──────────────────────────────────────────────── */
function pinSponsorToBottom(slumId) {
    var sponsorPanel = null;

    var sponsorCollapse = $("#compochk div.panel-collapse[name='Sponsor']");
    if (sponsorCollapse.length > 0) {
        sponsorPanel = sponsorCollapse.closest("[name='div_group']");
    }

    if (!sponsorPanel || sponsorPanel.length === 0) {
        $("#compochk > [name='div_group']").each(function () {
            if ($(this).find("a[name='chk_group']").text().trim().toLowerCase().indexOf("sponsor") !== -1) {
                sponsorPanel = $(this);
                return false;
            }
        });
    }

    if (!sponsorPanel || sponsorPanel.length === 0) {
        $("#compochk [name='chk1']").each(function () {
            if ($(this).val().toLowerCase().indexOf("sponsor") !== -1) {
                sponsorPanel = $(this).closest("[name='div_group']").parent().closest("[name='div_group']");
                return false;
            }
        });
    }

    if (sponsorPanel && sponsorPanel.length > 0) {
        var cloned = sponsorPanel.clone(true, true);
        sponsorPanel.remove();
        $("#sponsor-checkbox").html("").append(cloned);
        $("#sponsor-pinned").show();
    } else {
        $("#sponsor-pinned").hide();
    }

    /* initToiletTimeline is now called for ALL users ── */
    initToiletTimeline(slumId);
}
/* ── CLEAN TOILET TIMELINE ─────────────────────────────────────────────── */
/*
    Stops, left to right:
    - "Start"      always first, 0 toilets.
    - per year with work, split into Jan..Jun and Jul..Dec:
        both halves have work -> "Mid YYYY" (running total to 30 Jun) and
                                 "YYYY" (running total to 31 Dec)
        one half has work     -> just "YYYY"
      Years with no work get no stop.
    - the unfinished current year's year stop is named after its latest
      month, e.g. "Mar 2026".
    Every total is a running (cumulative) count of toilets.
*/

var _timelineRows = [];
var _timelineAllStops = [];
var _timelineActiveIndex = 0;
var _timelineHighlightColor = "#eb349e";

/* Slider units per stop: the thumb glides through these between stops. */
var TIMELINE_UNITS_PER_STOP = 100;
/* One autoplay step = glide + pause = 3.6 s. */
var TIMELINE_GLIDE_MS = 1400;
var TIMELINE_PAUSE_MS = 2200;
var TIMELINE_SETTLE_MS = 200;

var _TIMELINE_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/* Server's date ("as_of" in the API reply), so a wrong clock on the
   viewer's computer cannot change which year counts as unfinished. */
var _timelineAsOf = null;

/* Today; a function so it can be pinned in tests. */
function _timelineNow() {
    return _timelineAsOf || new Date();
}

/* ---------- DATA NORMALIZATION ---------- */

/* "YYYY-MM-DD" read as a local date, so the month never shifts with the
   browser's time zone. */
function _parseTimelineDate(value) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value || ""));
    if (m) return new Date(+m[1], +m[2] - 1, +m[3]);
    var d = new Date(value);
    return isNaN(d.getTime()) ? null : d;
}

function _normalizeTimelineRows(monthlyData) {
    var rows = [];

    (monthlyData || []).forEach(function (item) {
        var d = _parseTimelineDate(item.month_end_date);
        if (!d) return;

        rows.push({
            date: d,
            month: item.month || "",
            month_end_date: item.month_end_date,
            house_numbers: Array.isArray(item.house_numbers) ? item.house_numbers.slice() : [],
            completion_dates: (item.completion_dates && typeof item.completion_dates === "object")
                ? item.completion_dates : {}
        });
    });

    rows.sort(function (a, b) {
        return a.date.getTime() - b.date.getTime();
    });

    return rows;
}

/* ---------- STOP BUILDER ---------- */

function _buildTimelineStops(rows) {
    if (!rows || rows.length === 0) return [];

    var currentYear = _timelineNow().getFullYear();
    var stops = [{ type: "start", label: "Start", house_numbers: [], total: 0 }];
    var seen = {};
    var running = [];

    function addHouses(list) {
        for (var i = 0; i < list.length; i++) {
            var h = String(list[i]);
            if (!seen[h]) {
                seen[h] = true;
                running.push(h);
            }
        }
    }

    /* mStart / mEnd: first and last month (year * 12 + month) of the period
       the stop covers; the slider maps between stops by these. */
    function pushStop(type, label, year, period, mStart, mEnd) {
        stops.push({
            type: type,
            year: year,
            period: period,
            mStart: mStart,
            mEnd: mEnd,
            label: label,
            house_numbers: running.slice(),
            total: running.length
        });
    }

    /* Group by year, then by half. */
    var years = [];
    var byYear = {};
    rows.forEach(function (r) {
        var y = r.date.getFullYear();
        if (!byYear[y]) {
            byYear[y] = { h1: [], h2: [], lastDate: r.date };
            years.push(y);
        }
        var half = r.date.getMonth() <= 5 ? "h1" : "h2";
        byYear[y][half] = byYear[y][half].concat(r.house_numbers);
        if (r.date > byYear[y].lastDate) byYear[y].lastDate = r.date;
    });
    years.sort(function (a, b) { return a - b; });

    years.forEach(function (y) {
        var g = byYear[y];
        if (!g.h1.length && !g.h2.length) return;

        /* Period each stop covers, for the readout: "Jan–Jun 2024",
           "Jul–Dec 2024", "Jan–Dec 2024", or up to the latest month in the
           unfinished current year, e.g. "Jan–Mar 2026". */
        var endMonth = (y === currentYear) ? g.lastDate.getMonth() : 11;
        function period(fromMonth) {
            return (fromMonth === endMonth)
                ? _TIMELINE_MONTHS[endMonth] + " " + y
                : _TIMELINE_MONTHS[fromMonth] + "–" + _TIMELINE_MONTHS[endMonth] + " " + y;
        }

        var yearFrom = 0;
        if (g.h1.length && g.h2.length) {
            addHouses(g.h1);
            pushStop("mid", "Mid " + y, y, "Jan–Jun " + y, y * 12, y * 12 + 5);
            addHouses(g.h2);
            yearFrom = 6;
        } else {
            addHouses(g.h1.length ? g.h1 : g.h2);
        }

        var label = (y === currentYear)
            ? _TIMELINE_MONTHS[g.lastDate.getMonth()] + " " + y
            : String(y);
        pushStop("year", label, y, period(yearFrom), y * 12 + yearFrom, y * 12 + endMonth);
    });

    if (stops.length < 2) return [];
    /* Start ends the month before the first period begins. */
    stops[0].mEnd = stops[1].mStart - 1;
    stops[0].mStart = stops[0].mEnd;
    return stops;
}

/* ---------- HOUSES BY MONTH ---------- */
/*
    The slider resolves to months: a house lights up in the month its toilet
    was completed. The exact day (completion_dates, when the API sends it)
    is shown in the house's popup.
    _timelineHouses is every house once, at its first month, sorted by
    month. For a month M the lit houses are always a prefix of that list, so
    moving the slider only adds or removes the houses that cross M.
*/

var _timelineHouses = [];
var _timelineHouseDates = {};
var _timelineLit = 0;
var _timelineLayerCache = {};
var _timelineMissing = {};
var _timelineGroup = null;

function _timelineMonthIndex(d) {
    return d.getFullYear() * 12 + d.getMonth();
}

function _timelineMonthName(m) {
    return _TIMELINE_MONTHS[((m % 12) + 12) % 12] + " " + Math.floor(m / 12);
}

function _buildTimelineHouses(rows) {
    var seen = {};
    var out = [];
    _timelineHouseDates = {};
    rows.forEach(function (r) {
        var m = _timelineMonthIndex(r.date);
        (r.house_numbers || []).forEach(function (h) {
            var key = String(h);
            if (seen[key]) return;
            seen[key] = true;
            out.push({ key: key, m: m });
            var d = _parseTimelineDate(r.completion_dates && r.completion_dates[key]);
            if (d) _timelineHouseDates[key] = d;
        });
    });
    out.sort(function (a, b) { return a.m - b.m; });
    return out;
}

/* Number of houses completed in or before month m. */
function _timelineCountUpTo(m) {
    var lo = 0, hi = _timelineHouses.length;
    while (lo < hi) {
        var mid = (lo + hi) >> 1;
        if (_timelineHouses[mid].m <= m) lo = mid + 1; else hi = mid;
    }
    return lo;
}

function _timelineHouseLayer(key) {
    if (_timelineLayerCache[key]) return _timelineLayerCache[key];
    if (typeof houses === "undefined" || !houses) return null;
    var shape = houses[key] || houses[parseInt(key, 10)];
    if (!shape) return null;

    var fillCol = _timelineHighlightColor;
    var strokeCol = (fillCol === "#FFD700") ? "#b8860b" : "#eb349e";
    var built = _timelineHouseDates[key];
    var builtText = built
        ? "<br>Toilet completed " + built.getDate() + " " +
          _TIMELINE_MONTHS[built.getMonth()] + " " + built.getFullYear()
        : "";
    var layer = L.geoJson(shape, {
        style: {
            color: strokeCol,
            opacity: 0.8,
            weight: 1,
            fillColor: fillCol,
            fillOpacity: 0.65
        },
        onEachFeature: function (feature, lyr) {
            if (feature && feature.properties && feature.properties.name) {
                var name = feature.properties.name;
                lyr.bindPopup("House: " + escapeHtml(name) + builtText, { autoPan: true });
                lyr.on("mouseover", function () { this.openPopup(); });
                lyr.on("mouseout", function () { this.closePopup(); });
                lyr.on("click", function () { household_details(name); });
            }
        }
    });
    _timelineLayerCache[key] = layer;
    return layer;
}

function _timelineGroupLayer() {
    if (!_timelineGroup) _timelineGroup = L.layerGroup();
    if (typeof map !== "undefined" && map && !map.hasLayer(_timelineGroup)) {
        _timelineGroup.addTo(map);
    }
    return _timelineGroup;
}

/* Light exactly the houses completed in or before month m, touching only
   those whose state changes. A house whose shape has not loaded yet is
   retried on the next call. */
function _timelineLightUpTo(m) {
    var target = _timelineCountUpTo(m);
    var group = _timelineGroupLayer();
    var i, layer;

    for (i = _timelineLit; i < target; i++) {
        layer = _timelineHouseLayer(_timelineHouses[i].key);
        if (layer) group.addLayer(layer); else _timelineMissing[i] = true;
    }
    for (i = _timelineLit - 1; i >= target; i--) {
        delete _timelineMissing[i];
        layer = _timelineLayerCache[_timelineHouses[i].key];
        if (layer) group.removeLayer(layer);
    }
    _timelineLit = target;

    Object.keys(_timelineMissing).forEach(function (k) {
        var idx = +k;
        if (idx >= target) { delete _timelineMissing[k]; return; }
        layer = _timelineHouseLayer(_timelineHouses[idx].key);
        if (layer) { group.addLayer(layer); delete _timelineMissing[k]; }
    });
    return target;
}

function clearTimelineLayers() {
    if (_timelineGroup) _timelineGroup.clearLayers();
    _timelineLit = 0;
    _timelineMissing = {};
}

/* ---------- SLIDER <-> MONTH ---------- */
/*
    Stops sit at equal spacing on the slider (TIMELINE_UNITS_PER_STOP each).
    Between stop k and k+1 the position maps linearly to months, from
    stop k's last month to stop k+1's last month. Where whole years with no
    work lie between two stops, the first part of that stretch passes
    through them and lights nothing.
*/

function _timelineSlider() {
    return document.getElementById("timelineSlider");
}

function _timelineIndexToSliderValue(index) {
    return index * TIMELINE_UNITS_PER_STOP;
}

function _timelineUnits(value) {
    var n = _timelineAllStops.length;
    var u = (parseFloat(value) || 0) / TIMELINE_UNITS_PER_STOP;
    return Math.max(0, Math.min(Math.max(0, n - 1), u));
}

function _timelineUnitsToMonth(u) {
    var n = _timelineAllStops.length;
    if (!n) return 0;
    if (n === 1) return _timelineAllStops[0].mEnd;
    var k = Math.min(n - 2, Math.floor(u));
    var f = u - k;
    var a = _timelineAllStops[k].mEnd;
    var b = _timelineAllStops[k + 1].mEnd;
    return Math.floor(a + f * (b - a) + 1e-6);
}

/* Index of the last stop reached at u. */
function _timelineReachedIndex(u) {
    return Math.floor(u + 1e-6);
}

/* ---------- PERIOD TEXT ---------- */

function _timelineToiletsText(n) {
    return n + (n === 1 ? " toilet" : " toilets");
}

function _timelineYearSpan(m1, m2) {
    var y1 = Math.floor(m1 / 12), y2 = Math.floor(m2 / 12);
    return y1 === y2 ? String(y1) : y1 + "–" + y2;
}

/* Whole years with no work between stop k-1 and stop k; null when none. */
function _timelineEmptyYears(k) {
    var prev = _timelineAllStops[k - 1];
    var stop = _timelineAllStops[k];
    if (!prev || !stop || !prev.year || !stop.year) return null;
    var from = prev.year + 1;
    var to = stop.year - 1;
    if (to < from) return null;
    return {
        full: (to === from ? String(from) : from + "–" + to) + ": no toilets built",
        short: (to === from ? String(from) : from + "–" + String(to).slice(-2)) + ": none"
    };
}

function _timelineDelta(k) {
    if (k <= 0) return 0;
    return _timelineAllStops[k].total - _timelineAllStops[k - 1].total;
}

function _timelineFirstYear() {
    var s = _timelineAllStops[1];
    return s && s.year ? s.year : null;
}

function _timelineStopName(k) {
    var stop = _timelineAllStops[k];
    if (stop.type === "start") {
        var y = _timelineFirstYear();
        return y ? "Before " + y : "Start";
    }
    return stop.label;
}

function _timelineStopAria(k) {
    var stop = _timelineAllStops[k];
    if (stop.type === "start") return _timelineStopName(k) + ": no toilets built yet";
    var empty = _timelineEmptyYears(k);
    return (empty ? empty.full + ". " : "") +
        (stop.period || stop.label) + ": " + _timelineToiletsText(_timelineDelta(k)) + " built, " +
        stop.total + " in total";
}

/* Readout for month m at slider position u. Every number names its period:
     line 1  "165 toilets by Dec 2024"
     line 2  "+15 built in Jan–Dec 2024"   at a stop
             "+9 built in Jan–Aug 2024"    part-way through a period
             "None built in 2022–2023"     in empty years between stops */
function _timelineReadoutHtml(m, u) {
    var n = _timelineAllStops.length;
    var count = _timelineCountUpTo(m);
    var k = Math.min(n - 1, _timelineReachedIndex(u));
    var stop = _timelineAllStops[k];
    var line1, line2;

    if (k === 0 && m <= stop.mEnd) {
        var y = _timelineFirstYear();
        line1 = '<b>0</b> toilets' + (y ? ' before ' + y : '');
        line2 = 'None built yet';
    } else {
        line1 = '<b>' + count + '</b> ' + (count === 1 ? 'toilet' : 'toilets') +
            ' by ' + escapeHtml(_timelineMonthName(m));
        var next = _timelineAllStops[k + 1];
        if (!next || m <= stop.mEnd) {
            line2 = '<b class="tl-accent">+' + _timelineDelta(k) + '</b> built in ' +
                escapeHtml(stop.period || stop.label);
        } else if (m < next.mStart) {
            line2 = 'None built in ' + escapeHtml(_timelineYearSpan(stop.mEnd + 1, m));
        } else {
            var built = count - stop.total;
            var from = next.mStart;
            var range = (from === m)
                ? _timelineMonthName(m)
                : _TIMELINE_MONTHS[from % 12] + "–" + _timelineMonthName(m);
            line2 = built > 0
                ? '<b class="tl-accent">+' + built + '</b> built in ' + escapeHtml(range)
                : 'None yet in ' + escapeHtml(range);
        }
    }
    return '<span class="tl-stat-total">' + line1 + '</span>' +
        '<span class="tl-stat-period">' + line2 + '</span>';
}

/* ---------- RENDER ---------- */
/*
    One bar along the bottom of the map:
      [play]  rail: a dot per stop on the slider track, segments filled up
              to the thumb (dashed over whole empty years); under it, each
              stop's name with the toilets built in its own period
              ("2024 +15"), and "2022–23: none" in an empty gap.   [stat]
*/

var _timelineShownMonth = null;
var _timelineShownReached = null;

function renderMapTimeline() {
    var rail = document.getElementById("map-timeline");
    var labels = document.getElementById("timelineLabels");
    if (!rail || !labels) return;
    _timelineShownMonth = null;
    _timelineShownReached = null;
    if (!_timelineAllStops.length) {
        rail.innerHTML = "";
        labels.innerHTML = "";
        return;
    }

    var railHtml = "";
    var labelHtml = "";
    for (var k = 0; k < _timelineAllStops.length; k++) {
        if (k > 0) {
            var empty = _timelineEmptyYears(k);
            railHtml += '<div class="tl-seg' + (empty ? ' tl-seg-empty' : '') + '" data-gap="' + k + '">' +
                '<div class="tl-seg-fill"></div></div>';
            if (empty) {
                labelHtml += '<span class="tl-empty-cap" data-gap="' + k + '" title="' + escapeHtml(empty.full) + '">' +
                    escapeHtml(empty.short) + '</span>';
            }
        }
        railHtml += '<span class="tl-dot' + (_timelineAllStops[k].type === "mid" ? ' tl-dot-mid' : '') +
            '" data-stop="' + k + '"></span>';
        labelHtml += '<button type="button" class="tl-node' + (_timelineAllStops[k].type === "mid" ? ' tl-node-mid' : '') +
            '" data-stop="' + k + '" title="' + escapeHtml(_timelineStopAria(k)) +
            '" aria-label="' + escapeHtml(_timelineStopAria(k)) + '">' +
            '<span class="tl-node-label">' + escapeHtml(_timelineStopName(k)) + '</span>' +
            (k > 0 ? ' <span class="tl-node-delta">+' + _timelineDelta(k) + '</span>' : '') +
            '</button>';
    }
    rail.innerHTML = railHtml;
    labels.innerHTML = labelHtml;
    _layoutMapTimeline();
}

/* Apply a slider value: light houses for its month, fill the rail, and
   refresh text and stop states only when the month or reached stop
   changes, so a glide costs almost nothing per frame. */
function _timelineApplyValue(value) {
    var n = _timelineAllStops.length;
    if (!n) return;
    var u = _timelineUnits(value);
    var m = _timelineUnitsToMonth(u);
    var reached = Math.min(n - 1, _timelineReachedIndex(u));

    var rail = document.getElementById("map-timeline");
    if (rail) {
        rail.querySelectorAll(".tl-seg").forEach(function (el) {
            var k = parseInt(el.getAttribute("data-gap"), 10);
            el.firstChild.style.width = (Math.max(0, Math.min(1, u - (k - 1))) * 100) + "%";
        });
    }

    if (m !== _timelineShownMonth || reached !== _timelineShownReached) {
        _timelineLightUpTo(m);
        var readout = document.getElementById("sliderReadout");
        if (readout) readout.innerHTML = _timelineReadoutHtml(m, u);
    }
    _timelineShownMonth = m;

    _timelineActiveIndex = reached;
    CURRENT_INDEX = reached;
    if (reached !== _timelineShownReached) {
        _timelineShownReached = reached;
        document.querySelectorAll("#map-timeline .tl-dot, #timelineLabels .tl-node").forEach(function (el) {
            var k = parseInt(el.getAttribute("data-stop"), 10);
            el.classList.toggle("is-past", k <= reached);
            el.classList.toggle("is-active", k === reached);
            if (el.tagName === "BUTTON") el.setAttribute("aria-current", k === reached ? "step" : "false");
        });
        _layoutMapTimeline();
        _setTimelinePlayButton(_timelinePlaying);
    }
}

/* Keep Leaflet's bottom controls (attribution, scale) clear of the bar. */
function _syncMapControlOffsets() {
    var open = $("#map-timeline-container").is(":visible");
    var bottom = open ? ($("#map-timeline-container .tl-bar").outerHeight() || 0) + 14 : 0;
    $("#map .leaflet-bottom").css("margin-bottom", bottom ? bottom + "px" : "");
    $("#map .leaflet-top").css("margin-top", "");
}

/* Thumb half-width: stop k sits at THUMB + k/(n-1) * (width - 2*THUMB). */
var TIMELINE_THUMB_INSET = 8;

/* Place dots, segments and labels; then show names greedily so none
   collide: the reached stop and both ends first, then years, then Mid
   stops. Hidden names keep their dot and tooltip. */
function _layoutMapTimeline() {
    var container = document.getElementById("map-timeline-container");
    var scrub = document.getElementById("timelineScrub");
    var n = _timelineAllStops.length;
    if (container) {
        container.classList.toggle("tl-narrow", container.offsetWidth > 0 && container.offsetWidth < 520);
    }
    _syncMapControlOffsets();
    if (!scrub || !n || !scrub.offsetWidth) return;

    var w = scrub.clientWidth;
    var inset = TIMELINE_THUMB_INSET;
    var xs = [];
    for (var k = 0; k < n; k++) {
        xs.push(n > 1 ? inset + (k / (n - 1)) * (w - 2 * inset) : w / 2);
    }

    document.querySelectorAll("#map-timeline .tl-dot").forEach(function (el) {
        el.style.left = xs[+el.getAttribute("data-stop")] + "px";
    });
    document.querySelectorAll("#map-timeline .tl-seg").forEach(function (el) {
        var i = +el.getAttribute("data-gap");
        el.style.left = xs[i - 1] + "px";
        el.style.width = (xs[i] - xs[i - 1]) + "px";
    });

    /* Label extents: ends are anchored inward so they never leave the bar. */
    var nodes = [];
    document.querySelectorAll("#timelineLabels .tl-node").forEach(function (el) {
        nodes[+el.getAttribute("data-stop")] = el;
    });
    var ext = nodes.map(function (el, i) {
        var lw = el.scrollWidth;
        var left;
        if (n > 1 && i === 0) left = xs[i] - inset;
        else if (n > 1 && i === n - 1) left = xs[i] + inset - lw;
        else left = xs[i] - lw / 2;
        left = Math.max(0, Math.min(w - lw, left));
        el.style.left = left + "px";
        return [left, left + lw];
    });

    var reached = Math.min(n - 1, _timelineActiveIndex);
    function rank(i) {
        if (i === reached) return 0;
        if (i === 0 || i === n - 1) return 1;
        return _timelineAllStops[i].type === "mid" ? 3 : 2;
    }
    var order = [];
    for (k = 0; k < n; k++) order.push(k);
    order.sort(function (a, b) { return rank(a) - rank(b) || a - b; });
    var shown = [];
    order.forEach(function (i) {
        var e = ext[i];
        var clash = shown.some(function (r) { return e[0] < r[1] + 8 && r[0] < e[1] + 8; });
        var show = rank(i) === 0 || !clash;
        if (show) shown.push(e);
        nodes[i].classList.toggle("tl-quiet", !show);
    });

    document.querySelectorAll("#timelineLabels .tl-empty-cap").forEach(function (el) {
        var i = +el.getAttribute("data-gap");
        var mid = (xs[i - 1] + xs[i]) / 2;
        el.style.display = "";
        var half = el.scrollWidth / 2 + 4;
        el.style.left = (mid - el.scrollWidth / 2) + "px";
        var fits = !shown.some(function (r) { return mid - half < r[1] && r[0] < mid + half; });
        el.style.display = fits ? "" : "none";
    });
}

$(window).off("resize.timelineLayout").on("resize.timelineLayout", _layoutMapTimeline);
if (window.ResizeObserver) {
    $(function () {
        var c = document.getElementById("map-timeline-container");
        if (c) new ResizeObserver(function () { _layoutMapTimeline(); }).observe(c);
    });
}

/* ---------- NAVIGATION ---------- */

/* Jump to a stop. The thumb is only moved when source is not "slider"
   (a drag or glide already placed it). */
function goToTimelineStop(index, source) {
    if (!_timelineAllStops.length) return;
    var maxIndex = _timelineAllStops.length - 1;
    if (index < 0) index = 0;
    if (index > maxIndex) index = maxIndex;

    var slider = _timelineSlider();
    var value = _timelineIndexToSliderValue(index);
    if (slider && source !== "slider") slider.value = value;
    _timelineApplyValue(slider ? slider.value : value);
}

/* ---------- GLIDE + AUTOPLAY ---------- */

var _timelineGlideFrame = null;
var _timelinePauseTimer = null;
var _timelinePlaying = false;
/* Bumped on every slum load so a late response for an earlier slum is ignored. */
var _timelineRequestSeq = 0;

function _timelineReducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

function _cancelTimelineMotion() {
    if (_timelineGlideFrame !== null) {
        cancelAnimationFrame(_timelineGlideFrame);
        _timelineGlideFrame = null;
    }
    if (_timelinePauseTimer !== null) {
        clearTimeout(_timelinePauseTimer);
        _timelinePauseTimer = null;
    }
}

/* Glide the thumb to a stop; houses light month by month on the way. */
function _glideToTimelineStop(index, duration, onArrive) {
    _cancelTimelineMotion();
    var slider = _timelineSlider();
    var target = _timelineIndexToSliderValue(index);

    function arrive() {
        _timelineGlideFrame = null;
        if (slider) slider.value = target;
        goToTimelineStop(index, "slider");
        if (onArrive) onArrive();
    }

    var from = slider ? (parseFloat(slider.value) || 0) : target;
    if (!slider || from === target || duration <= 0 || _timelineReducedMotion()) {
        arrive();
        return;
    }

    var t0 = null;
    function frame(ts) {
        if (t0 === null) t0 = ts;
        var p = Math.min(1, (ts - t0) / duration);
        var eased = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
        slider.value = from + (target - from) * eased;
        if (p < 1) {
            _timelineApplyValue(slider.value);
            _timelineGlideFrame = requestAnimationFrame(frame);
        } else {
            arrive();
        }
    }
    _timelineGlideFrame = requestAnimationFrame(frame);
}

/* Play / Pause / Replay (at the last stop). */
function _setTimelinePlayButton(playing) {
    var btn = document.getElementById("timelinePlayBtn");
    if (!btn) return;
    var atEnd = _timelineAllStops.length > 1 && _timelineActiveIndex >= _timelineAllStops.length - 1;
    var state = playing ? "pause" : (atEnd ? "replay" : "play");
    var label = { play: "Play", pause: "Pause", replay: "Replay from the start" }[state];
    btn.setAttribute("data-state", state);
    btn.setAttribute("aria-label", label);
    btn.setAttribute("title", label);
    btn.setAttribute("aria-pressed", playing ? "true" : "false");
}

function stopTimelineAutoplay() {
    _timelinePlaying = false;
    _cancelTimelineMotion();
    _setTimelinePlayButton(false);
}

function _timelineAutoplayStep() {
    if (!_timelinePlaying) return;
    var last = _timelineAllStops.length - 1;
    if (_timelineActiveIndex >= last) {
        stopTimelineAutoplay();
        return;
    }
    _glideToTimelineStop(_timelineActiveIndex + 1, TIMELINE_GLIDE_MS, function () {
        if (!_timelinePlaying) return;
        if (_timelineActiveIndex >= last) {
            stopTimelineAutoplay();
            return;
        }
        _timelinePauseTimer = setTimeout(_timelineAutoplayStep, TIMELINE_PAUSE_MS);
    });
}

function startTimelineAutoplay() {
    stopTimelineAutoplay();
    if (_timelineAllStops.length < 2) return;

    _timelinePlaying = true;
    _setTimelinePlayButton(true);

    /* Play at the end replays from the beginning. */
    if (_timelineActiveIndex >= _timelineAllStops.length - 1) {
        goToTimelineStop(0);
        _timelinePauseTimer = setTimeout(_timelineAutoplayStep, TIMELINE_PAUSE_MS);
    } else {
        _timelineAutoplayStep();
    }
}

/* ---------- CONTROLS ---------- */

function _setTimelineControlsEnabled(enabled) {
    var slider = _timelineSlider();
    if (slider) slider.disabled = !enabled;
    var btn = document.getElementById("timelinePlayBtn");
    if (btn) btn.disabled = !enabled;
    $("#map-timeline-container").toggleClass("tl-no-data", !enabled);
}

/* Drop everything held for the previous slum: stops, houses and their
   cached layers, slider position, rail and readout. */
function _clearTimelineState() {
    stopTimelineAutoplay();
    clearTimelineLayers();
    _timelineLayerCache = {};
    _timelineRows = [];
    _timelineAllStops = [];
    _timelineHouses = [];
    _timelineHouseDates = {};
    _timelineAsOf = null;
    _timelineActiveIndex = 0;
    CURRENT_INDEX = 0;

    var slider = _timelineSlider();
    if (slider) {
        slider.max = 0;
        slider.value = 0;
    }
    var readout = document.getElementById("sliderReadout");
    if (readout) readout.innerHTML = '<span class="tl-stat-total">—</span>';
    renderMapTimeline();
}

function _showTimelineNoData() {
    _clearTimelineState();
    _setTimelineControlsEnabled(false);

    var readout = document.getElementById("sliderReadout");
    if (readout) readout.innerHTML = '<span class="tl-stat-total">No data</span>';
    $("#timelineLabels").html('<span class="tl-no-data-msg">No toilet data for this slum</span>');

    $("#timeline-toggle-note").text("No data for this slum.");
    $("#timeline-toggle-slot").show();
    _syncMapControlOffsets();
}

/* ---------- INIT ---------- */

function initToiletTimeline(slumId) {
    if (!slumId) return;

    var requestSeq = ++_timelineRequestSeq;
    _clearTimelineState();
    _setTimelineControlsEnabled(false);

    $("#sponsor-pinned").show();

    var containerVisible = $("#map-timeline-container").is(":visible");
    $("#timeline-toggle-slot").html(
        '<div id="timeline-toggle-note" style="font-size:11px;font-weight:600;margin-top:2px;margin-bottom:6px;color:#2471a3;">' +
        'Explore toilet construction impact over time.</div>' +
        '<button id="toggleTimeline" class="action-btn">' +
        (containerVisible ? "Hide Impact Over Time" : "Show Impact Over Time") +
        '</button>'
    );

    fetch("/component/household-month-dates/?slum_id=" + encodeURIComponent(slumId))
        .then(function (res) {
            if (res.status === 403 || res.status === 404) {
                return { noData: true };
            }
            if (!res.ok) {
                throw new Error("Timeline request failed: " + res.status);
            }
            return res.json();
        })
        .then(function (data) {
            if (requestSeq !== _timelineRequestSeq) return;

            if (data && data.noData) {
                _showTimelineNoData();
                return;
            }

            _timelineAsOf = _parseTimelineDate(data && data.as_of);

            var scope = String((data && data.scope) || "").toLowerCase();
            _timelineHighlightColor = (scope === "all") ? "#FFD700" : "#eb349e";

            _timelineRows = _normalizeTimelineRows(data && data.monthly_data);
            _timelineAllStops = _buildTimelineStops(_timelineRows);
            _timelineHouses = _buildTimelineHouses(_timelineRows);

            /* A slum with no completed toilets gets the same "No data"
               state as a 403/404, not a vanished control. */
            if (!_timelineAllStops.length) {
                _showTimelineNoData();
                return;
            }

            $("#timeline-toggle-slot").show();
            _setTimelineControlsEnabled(true);

            var slider = _timelineSlider();
            if (slider) {
                slider.min = 0;
                slider.max = _timelineIndexToSliderValue(_timelineAllStops.length - 1);
                slider.step = 1;
                slider.value = 0;
            }

            renderMapTimeline();
            goToTimelineStop(0);
        })
        .catch(function () {
            if (requestSeq !== _timelineRequestSeq) return;
            _clearTimelineState();
            $("#map-timeline-container").hide();
            $("#timeline-toggle-slot").hide();
            _syncMapControlOffsets();
        });
}

/* ---------- RESET ---------- */

function _resetTimeline() {
    stopTimelineAutoplay();
    if (_timelineAllStops.length) {
        goToTimelineStop(0);
    } else {
        clearTimelineLayers();
    }
}

/* ---------- EVENTS ---------- */

$(document).off("click.timelineWindow click.timelinePill click.timeline", ".tl-node")
    .on("click.timelineWindow", ".tl-node", function () {
        var idx = parseInt($(this).attr("data-stop"), 10);
        if (!isNaN(idx)) {
            stopTimelineAutoplay();
            _glideToTimelineStop(idx, TIMELINE_GLIDE_MS);
        }
    });

/* Dragging moves through time: the map and totals follow the thumb's
   month, and the thumb stays where it is released. */
$(document).off("input.timelineWindow input.timelineSlider input.timeline", "#timelineSlider")
    .on("input.timelineWindow", "#timelineSlider", function () {
        stopTimelineAutoplay();
        _timelineApplyValue(this.value);
    });

/* Arrow keys, Home and End move one stop at a time. */
$(document).off("keydown.timelineKeys", "#timelineSlider")
    .on("keydown.timelineKeys", "#timelineSlider", function (e) {
        var n = _timelineAllStops.length;
        if (!n) return;
        var u = _timelineUnits(this.value);
        var target = null;
        if (e.key === "ArrowRight" || e.key === "ArrowUp") target = Math.floor(u + 1e-6) + 1;
        else if (e.key === "ArrowLeft" || e.key === "ArrowDown") target = Math.ceil(u - 1e-6) - 1;
        else if (e.key === "Home") target = 0;
        else if (e.key === "End") target = n - 1;
        if (target === null) return;
        e.preventDefault();
        stopTimelineAutoplay();
        _glideToTimelineStop(Math.max(0, Math.min(n - 1, target)), TIMELINE_SETTLE_MS);
    });

/* Play / Pause / Replay */
$(document).off("click.timelinePlay", "#timelinePlayBtn")
    .on("click.timelinePlay", "#timelinePlayBtn", function () {
        if (this.disabled) return;
        if (_timelinePlaying) {
            stopTimelineAutoplay();
        } else {
            startTimelineAutoplay();
        }
    });

/* Toggle timeline show/hide */
$(document).off("click.toggleTimeline", "#toggleTimeline")
    .on("click.toggleTimeline", "#toggleTimeline", function () {
        var container = $("#map-timeline-container");
        if (container.is(":visible")) {
            container.hide();
            $(this).text("Show Impact Over Time");
            _resetTimeline();
            _syncMapControlOffsets();
        } else {
            container.show();
            $(this).text("Hide Impact Over Time");
            _layoutMapTimeline();
        }
    });

/* Filter panel checkboxes; bound before structureWatch so they run first, as the old inline handlers did. */
$(document).off("click.filterPanel")
    .on("click.filterPanel", "[name=grpchk]", function () { checkAllGroup(this); })
    .on("click.filterPanel", "[name=chk1]", function () { checkSingleGroup(this); });

/* Hide timeline when Structure checkbox is unchecked */
$(document).off("click.structureWatch", "[name=chk1]")
    .on("click.structureWatch", "[name=chk1]", function () {
        if ($(this).val() === "Structure" && !$(this).is(":checked")) {
            var container = $("#map-timeline-container");
            if (container.is(":visible")) {
                container.hide();
                $("#toggleTimeline").text("Show Impact Over Time");
                _resetTimeline();
                _syncMapControlOffsets();
            }
        }
    });

/* Refresh confirm: open */
$(document).off("click.refreshOpen", "#refreshComponents")
    .on("click.refreshOpen", "#refreshComponents", function (e) {
        e.stopPropagation();
        $("#refreshConfirmBox").toggleClass("show");
    });

/* Refresh confirm: cancel */
$(document).off("click.refreshCancel", "#refreshConfirmNo")
    .on("click.refreshCancel", "#refreshConfirmNo", function (e) {
        e.stopPropagation();
        $("#refreshConfirmBox").removeClass("show");
    });

/* Refresh confirm: outside click */
$(document).off("click.refreshOutside")
    .on("click.refreshOutside", function (e) {
        if (!$(e.target).closest("#compochk_refresh").length) {
            $("#refreshConfirmBox").removeClass("show");
        }
    });

/* Refresh confirm: yes — force refresh */
$(document).off("click.refreshYes", "#refreshConfirmYes")
    .on("click.refreshYes", "#refreshConfirmYes", function (e) {
        e.stopPropagation();
        $("#refreshConfirmBox").removeClass("show");

        var btn = $("#refreshComponents");
        var slumId = global_slum_id;

        btn.prop("disabled", true).text("Refreshing...");
        /* A forced refresh must never be served from, or leave behind, a stale
           client-side copy. */
        _slumCacheEvict(slumId);
        fullResetHouseholdSearch();
        resetComponentSelectionState();
        $("#compochk").html(
            '<div style="height:300px;width:100%;display:flex;align-items:center;justify-content:center;">' +
            '<div id="loading-img"></div></div>'
        );

        $.ajax({
            url: "/component/get_component/" + slumId + "?geom=panel",
            type: "GET",
            headers: { "Force-Refresh-Flag": "1" },
            success: function (result) {
                btn.prop("disabled", false).text("Refresh Components");
                _slumCachePut(slumId, result);

                Promise.all([
                    Promise.resolve(result),
                    $.ajax({ url: "/component/get_kobo_RIM_data/" + slumId, type: "GET", contenttype: "json" })
                ]).then(function (data) {
                    global_slum_id = slumId;
                    var visible = getQueryParam("mr");
                    if (visible === "1") {
                        readJSONFile("/admin/translations/?mr=" + visible, generate_filter, slumId, data[0]);
                    } else {
                        generate_filter(globalJsonData, slumId, data[0]);
                    }
                    generate_RIM(data[1]);
                });
            },
            error: function () {
                btn.prop("disabled", false).text("Refresh Components");
                $("#compochk").html(
                    '<div style="padding:10px;color:red;font-size:13px;">Failed to refresh. Please try again.</div>'
                );
            }
        });
    });


/* ── Spinner helpers ── */
function showSpinner() {
    if ($("#sra-map-spinner").length === 0) {
        $(".leaflet-container").css("position", "relative").append(
            '<div id="sra-map-spinner" style="' +
            'position:absolute;top:0;left:0;width:100%;height:100%;' +
            'background:rgba(0,0,0,0.35);z-index:9999;' +
            'display:flex;align-items:center;justify-content:center;">' +
            '<svg width="56" height="56" viewBox="0 0 56 56" xmlns="http://www.w3.org/2000/svg">' +
            '<circle cx="28" cy="28" r="22"' +
            ' fill="none" stroke="rgba(255,255,255,0.15)" stroke-width="5"/>' +
            '<circle cx="28" cy="28" r="22"' +
            ' fill="none" stroke="#ffffff" stroke-width="5"' +
            ' stroke-linecap="round"' +
            ' stroke-dasharray="35 100"' +
            ' style="animation:sra-spin 0.9s cubic-bezier(0.4,0,0.2,1) infinite;' +
            'transform-origin:28px 28px;"/>' +
            '</svg>' +
            '</div>'
        );
    }
    if ($("#sra-spin-style").length === 0) {
        $("head").append(
            '<style id="sra-spin-style">' +
            '@keyframes sra-spin{to{transform:rotate(360deg)}}' +
            '</style>'
        );
    }
}

/* ── SRA Transformation Slider ───────────────────────────────────────────── */

/*
 * DEV ONLY — set to 0 before deploying to production.
 */
var DEV_IMAGE_DELAY = 0;

function buildTransformationSlider(slumId, photosData) {
    var months = Object.keys(photosData);
    var total = months.length;
    if (total === 0) return;

    var overlayA = null;
    var overlayB = null;
    var loadingCount = 0;

    $("#right-panel").removeClass("active");

    function hideSpinner() {
        $("#sra-map-spinner").remove();
    }

    var labelsHtml = months.map(function (m) {
        return '<span style="flex:1;text-align:center;font-size:10px;">' + escapeHtml(m) + '</span>';
    }).join('');

    $("#sra-photo-label").text(months[0]);
    $("#sra-photo-desc").text(photosData[months[0]].description || '');
    $("#sra-slider").attr("max", total - 1).val(0);
    $("#sra-slider-labels").html(labelsHtml);
    /* CHANGE 3: generic id "photo-timeline-container" used in HTML */
    $("#photo-timeline-container").show();

    function makeLeafletOverlay(month, opacity, onLoaded) {
        var p = photosData[month];
        var c = p.coordinates;

        var bounds = [
            [c.south, c.west],
            [c.north, c.east]
        ];

        var overlay = L.imageOverlay("about:blank", bounds, {
            opacity: 0,
            interactive: false,
            bubblingMouseEvents: false,
            crossOrigin: true,
            className: 'map-overlay-img'
        });

        overlay.addTo(map);

        loadingCount++;
        showSpinner();

        function attachLoadEvents(targetOpacity) {
            overlay.once('load', function () {
                overlay.setOpacity(targetOpacity);
                loadingCount--;
                if (loadingCount <= 0) { loadingCount = 0; hideSpinner(); }
                if (typeof onLoaded === 'function') onLoaded();
            });
            overlay.once('error', function () {
                loadingCount--;
                if (loadingCount <= 0) { loadingCount = 0; hideSpinner(); }
            });
        }

        if (DEV_IMAGE_DELAY > 0) {
            setTimeout(function () {
                overlay.setUrl(p.photo_url);
                attachLoadEvents(opacity);
            }, DEV_IMAGE_DELAY);
        } else {
            overlay.setUrl(p.photo_url);
            attachLoadEvents(opacity);
        }

        return overlay;
    }

    var fc = photosData[months[0]].coordinates;
    map.fitBounds([
        [fc.south, fc.west],
        [fc.north, fc.east]
    ], { padding: [0, 0], maxZoom: 18 });
    map.setZoom(map.getZoom() - 1);

    overlayA = makeLeafletOverlay(months[0], 1);
    overlayB = makeLeafletOverlay(months[Math.min(1, total - 1)], 0);

    $(document).off("input.sraSlider", "#sra-slider")
        .on("input.sraSlider", "#sra-slider", function () {
            var val = parseFloat(this.value);
            var index = Math.floor(val);
            var fraction = val - index;

            var monthA = months[index];
            var monthB = months[Math.min(index + 1, total - 1)];

            var activeMonth = fraction < 0.5 ? monthA : monthB;
            $("#sra-photo-label").text(activeMonth);
            $("#sra-photo-desc").text(photosData[activeMonth].description || '');

            if (overlayA) { map.removeLayer(overlayA); overlayA = null; }
            if (overlayB) { map.removeLayer(overlayB); overlayB = null; }

            overlayA = makeLeafletOverlay(monthA, 1 - fraction);
            overlayB = makeLeafletOverlay(monthB, fraction);

            window._sraOverlayA = overlayA;
            window._sraOverlayB = overlayB;
        });

    window._sraOverlayA = overlayA;
    window._sraOverlayB = overlayB;
}
