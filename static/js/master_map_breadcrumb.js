//Class to handle breadcrumbs and there clicks with datatable refresh.

//Cities whose Admin Ward/Electoral Ward/Slum hierarchy doesn't reflect a
//meaningful drill-down (each level has a distinct name, so the generic
//consecutive-duplicate collapse in draw() doesn't apply), but the full
//breadcrumb chain is still not useful to show. For these, always render
//just the single deepest/current-level crumb.
var FORCE_SINGLE_CRUMB_CITIES = ["Mohanlalganj City", "Banthara Town"];

var Breadcrumbs = (function () {

    function Breadcrumbs(val) {
        this.val = val;
        this.mydatatable = null;
        this.datatable_data = [];
    }
    Object.defineProperty(Breadcrumbs.prototype, "val", {
        get: function () {
            return this._val;
        },
        set: function (val) {
            this._val = val;
            this.draw();
        },
        enumerable: true,
        configurable: true
    });
    //Re-draw the breadcrumb on update of val
    Breadcrumbs.prototype.draw = function () {
        let mydiv = $("#maplink");
        mydiv.html("");

        //Build the full crumb trail (Home + each level), then collapse runs of
        //consecutive identical names (e.g. Admin Ward/Electoral Ward/Slum sharing
        //the same name for single-level places) down to just the last one, so the
        //breadcrumb doesn't repeat the same label back-to-back.
        var crumbs = [{
            label: city.name,
            html: '<label id="Home" class="crumb" data-crumb-level="city">' + " <span style='text-decoration: underline;cursor:pointer;color:blue;'>" + escapeHtml(city.name) + "</span></label>"
        }];
        $.each(this.val, function (key, val) {
            crumbs.push({
                label: val,
                html: '<label id="' + escapeHtml(val) + '" class="crumb" data-crumb-level="area">' + " <span style='text-decoration: underline;cursor:pointer;color:blue;'>" + escapeHtml(val) + "</span></label>"
            });
        });

        var aTag = "   ";
        if (FORCE_SINGLE_CRUMB_CITIES.indexOf(city.name) > -1) {
            aTag += crumbs[crumbs.length - 1].html + "&nbsp;&nbsp; >> ";
        } else {
            for (var i = 0; i < crumbs.length; i++) {
                var isLastOfRun = (i === crumbs.length - 1) || (crumbs[i].label !== crumbs[i + 1].label);
                if (isLastOfRun) {
                    aTag += crumbs[i].html + "&nbsp;&nbsp; >> ";
                }
            }
        }
        mydiv.html((aTag.slice(0, aTag.length - 3)).trim());
        this.drawDatatable();
    }
    //Push the element
    Breadcrumbs.prototype.push = function (data) {
        data = data.trim();
        if (this.val.indexOf(data) < 0) {
            this.val.push(data);
            this.draw();
        }
    }
    //Remove element and redraw element
    Breadcrumbs.prototype.slice = function (removeIndi) {
        this.val.splice(removeIndi, 4);
        this.draw();

    }
    //Breadcrumb click event
    $(document).on("click", "#maplink label.crumb", function () {
        Breadcrumbs.prototype.breadcrumb_onClick(this, $(this).data("crumb-level") !== "city");
    });
    $(document).on("click", "span.datatable-slum", function () {
        Breadcrumbs.prototype.datatableSlum_onClick(this);
    });

    Breadcrumbs.prototype.breadcrumb_onClick = function (tag, flag) {
        let removeIndi = 0;
        let obj_click = city;
        let original = objBreadcrumb.val.length;
        let target = null;

        if (flag) {
            let textelement = (tag.textContent).toString().trim();
            removeIndi = objBreadcrumb.val.indexOf(textelement) + 1;
            if (removeIndi < objBreadcrumb.val.length) {
                objBreadcrumb.slice(removeIndi);
                target = parse_data[objBreadcrumb.val[0]];
                if (objBreadcrumb.val.length == 2)
                    target = target.content[objBreadcrumb.val[1]];
            }
        }
        else {
            objBreadcrumb.slice(removeIndi);
        }
        // Leave the slum first: unticking its layers clears every polygon on the map
        // (checkSingleGroup), so it must run before the ward or city is drawn again.
        if (original == 3 && original > objBreadcrumb.val.length) {
            $("#compochk").find("input[type=checkbox][name=grpchk]:checked").click();
            // Clean up SRA overlays
            // Hide SRA transformation slider
            $("#sra-timeline-container").hide();
            if (window._sraOverlayA) { window._sraOverlayA.setMap(null); window._sraOverlayA = null; }
            if (window._sraOverlayB) { window._sraOverlayB.setMap(null); window._sraOverlayB = null; }
            $("#compochk").html("");
            global_slum_id = 0;
            zindex = 0;
            lst_sponsor = [];
            parse_component = {};

            // Hide entire right panel UI when leaving slum level
            $("#right-panel").removeClass("active");
            clearActionButtons();
            $("#household-search-wrapper").hide();
            $("#sponsor-pinned").hide();
            resetWardBreakdownPanel();
            $("#compochk_refresh").html("");
            // Restore legend when leaving slum level
            if (legendControl && map) {
                legendControl.addTo(map);
            }
        }
        if (target) {
            target.obj.shape.fireEvent('click');
        }
        else if (!flag) {
            obj_click.shape.click();
        }
        areaLevelFromBreadcrumb();
    }
    //Datatable renderer
    Breadcrumbs.prototype.drawDatatable = function () {
        let data = parse_data;
        try {
            $.each(this.val, function (key, value) {
                data = data[value].content;
            });
        }
        catch (e) {
            data = [];
        }
        let _this = this;
        this.datatable_data = [];
        $.each(data, function (k, v) {
            _this.datatableParser(v, _this);
        });
        if (this.datatable_data.length > 0) {
            this.mydatatable = $("#datatable").dataTable({
                "aaData": this.datatable_data,
                "bDestroy": true,
                "order": [[0, "asc"]],
                "aoColumns": [{
                    "title": '<div style="font-size: large;font-weight: 900;">' + "Slums" + '</div>',
                    "mDataProp": "name",
                    "mRender": function (oObj, val, setval) {

                        var desc = "";
                        if (setval.legend.length > 0)
                            desc = ' (' + setval.legend.join(" >> ") + ')';
                        return '<div><span class="datatable-slum" style="font-weight: 900;font-size: small;color: blue;cursor: pointer;" name="divSlum" data="' + escapeHtml(setval.legend.join(":") + ":" + setval.name) + '">' + escapeHtml(setval.name + desc) + ' </span></div>' + '<div style="font-size: small;">' + escapeHtml(setval.info) + '</div>';
                    }
                }]
            });
            $("#datatablecontainer").show();
            $("#div_legend").show();
        }
        else {
            $("#datatablecontainer").hide();
            $("#div_legend").hide();
        }
    }
    //Data parser for datatable
    Breadcrumbs.prototype.datatableParser = function (data_val, bread) {
        let _this = bread;
        if (data_val.content != undefined && data_val.content != null) {
            $.each(data_val.content, function (key, val) {
                _this.datatableParser(val, _this);
            });
        }
        else {
            _this.datatable_data.push(data_val.obj);
        }

    }
    //Datatable row click event
    Breadcrumbs.prototype.datatableSlum_onClick = function (row) {
        data = $(row).attr("data");
        arr_data = data.split(":");
        objBreadcrumb.val = arr_data;
        $.each(arr_poly_disp, function (k, v) {
            if (v.name == arr_data[2]) {
                //map.fireEvent('click', {latlng:v.shape.getCenter()})
                var latlngPoint = v.shape.getBounds().getCenter();

                //map.fire('click',{latlng:L.latLng([latlngPoint.lat,latlngPoint.lng])});
                v.shape.fire('click');
            }
        });

    }
    return Breadcrumbs;
}());
