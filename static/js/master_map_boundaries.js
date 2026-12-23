/*
 * master_map_boundaries.js
 * Handles drawing of Admin Ward, Electoral Ward, and Slum polygons.
 */

var __extends = (this && this.__extends) || function (d, b) {
    for (var p in b) if (b.hasOwnProperty(p)) d[p] = b[p];
    function __() { this.constructor = d; }
    d.prototype = b === null ? Object.create(b) : (__.prototype = b.prototype, new __());
};

function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value).replace(/[&<>"']/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
}

/* The factsheet preview: its viewer, made on first use, and a number that changes each time one is opened or closed. */
var rimViewer = null, rimTurn = 0;

/* ── Polygon base class ──────────────────────────────────────────────────── */
/* Whole zoom levels only (the Google layer leaves fractional zooms grey), never deeper than its imagery. */
var SLUM_MAX_ZOOM = 19;

function fitWhole(bounds, maxZoom) {
    if (!bounds || !bounds.isValid()) { return; }
    map.setView(bounds.getCenter(), Math.min(maxZoom || SLUM_MAX_ZOOM, Math.floor(map.getBoundsZoom(bounds))));
}

var Polygon = (function () {
    function Polygon(obj_data) {
        this.type = obj_data.type;
        this.name = obj_data.name.trim();
        this.info = obj_data.info;
        this.legend = obj_data.legend;
        this.id = obj_data.id;
        this.officeAddress = obj_data.wardOfficeAddress || "";
        this.officerName = obj_data.wardOfficerName || "";
        this.officerTel = obj_data.wardOfficeTel || "";

        var slum_bgColor = "#A3A3FF";
        var slum_borderColor = "#3232FF";
        if (obj_data.associated) {
            slum_bgColor = "#FFA3A3";
            slum_borderColor = "#FF0000";
        }
        if (obj_data.current_status === "in_redevelopment") {
            slum_bgColor = "#ffc48a";
            slum_borderColor = "#ff7f00";
        }
        if (obj_data.current_status === "sra") {
            slum_bgColor = "#fbff00";
            slum_borderColor = "#ffd000";
        }
        this.bgColor = obj_data.bgColor || slum_bgColor;
        this.borderColor = obj_data.borderColor || slum_borderColor;

        /* shape setter triggers drawPolygon */
        this.shape = obj_data.lat;
    }

    Object.defineProperty(Polygon.prototype, "shape", {
        get: function () { return this._shape; },
        set: function (shape) { this._shape = this.drawPolygon(shape); },
        enumerable: true,
        configurable: true
    });

    Polygon.prototype.drawPolygon = function (bounds) {
        var poly_options = {
            color: this.borderColor,
            opacity: 0.7,
            weight: 2,
            fillColor: this.bgColor,
            fillOpacity: 0.4,
            name: this.name
        };
        var Poly = L.geoJson(bounds, { style: poly_options });
        var return_poly;
        Poly.eachLayer(function (layer) { return_poly = layer; });
        return return_poly;
    };

    Polygon.prototype.setListeners = function () {
        var shapename = this.name;
        if (this.type === "Slum") {
            shapename = "Slum : " + this.name;
        }
        this.shape.bindPopup(escapeHtml(shapename), { autoPan: true });
        this.shape.on({
            mouseover: function () { this.openPopup(); },
            mouseout: function () { this.closePopup(); }
        });
    };

    Polygon.prototype.show = function () {
        map.addLayer(this.shape);
        if (this.type === "Slum") { this.shape.bringToFront(); }
        arr_poly_disp.push(this);
        scheduleLegendRefresh();
    };

    Polygon.prototype.hide = function () {
        map.removeLayer(this.shape);
    };

    Polygon.prototype.hideAll = function () {
        $.each(arr_poly_disp, function (k, v) { map.removeLayer(v.shape); });
        arr_poly_disp = [];
        zIndex = 0;
    };

    Polygon.prototype.event_onClick = function () {
        this.hideAll();
        objBreadcrumb.push(this.name);

        /* Header */
        var myheader = $("#maphead");
        myheader.empty().append($("<h4>").text(this.name));
        myheader.find("h4").css("padding-top", "15px");

        /* Info */
        $("#mapdesc").text(this.info || "");

        /* Ward details */
        var wdhd = "";
        var wdadd = "";
        var wdname = "";

        if (this.officeAddress !== "") {
            wdhd = "<div><b>Details: </b></div>";

            wdadd = "<div class='row'><div class='col-md-2' style='margin-left:25px'><b>Address :</b> </div>";
            wdadd += "<div class='col-md-9'>" + escapeHtml(this.officeAddress ? this.officeAddress.trim() : " - ") + "</div></div>";

            wdname = "<div class='row'><div class='row' style='margin-left:25px'>";
            wdname += "<div class='col-md-2'><b>Name :</b></div>";
            wdname += "<div class='col-md-10'>" + escapeHtml(this.officerName || " - ") + "</div></div>";
            wdname += "<div class='row' style='margin-left:25px'>";
            wdname += "<div class='col-md-2'><b>Contact :</b></div>";
            wdname += "<div class='col-md-10'>" + escapeHtml(this.officerTel || " - ") + "</div></div></div>";
        }

        $("#wdhead").html(wdhd);
        $("#wdaddress").html(wdadd);
        $("#wdofficer").html(wdname);
    };

    return Polygon;
}());


/* ── Slum ────────────────────────────────────────────────────────────────── */
var Slum = (function (_super) {
    __extends(Slum, _super);

    function Slum(obj_data) {
        this.slumId = obj_data.id;
        this.legendKind = slumLegendKind(obj_data);
        _super.call(this, obj_data);
        _super.prototype.show.call(this);
        /* NOTE: we do NOT check factsheet availability at construction time.
           Doing so for every slum fires hundreds of API requests on page load.
           Instead we check on-demand when this slum becomes active. */
    }

    /* Called when a slum becomes active (click or direct URL).
       activeSlumId is the slumId at the moment of activation — passed in
       so we never race against the async global_slum_id assignment. */
    Slum.prototype._loadFactsheetBtn = function (activeSlumId) {
        var _this = this;
        /* Clear any previously shown button immediately */
        $("#factsheet-btn-slot").hide().html("");
        updateActionButtonRow();

        fetch("/admin/api/rim_factsheet_available/" + this.slumId + "/")
            .then(function (res) { return res.json(); })
            .then(function (data) {
                /* Only render if this slum is still the one that triggered
                   the load (guards against fast slum-switching) */
                if (data.available === true &&
                    String(activeSlumId) === String(_this.slumId)) {
                    _this._showFactsheetBtn();
                }
            })
            .catch(function (err) {
                console.error("Factsheet availability check failed:", err);
            });
    };

    /* Renders the "View Factsheet" button using the shared .action-btn class */
    Slum.prototype._showFactsheetBtn = function () {
        $("#factsheet-btn-slot").html(
            "<button class='action-btn' data-factsheet-slum='" + escapeHtml(this.slumId) + "'>" +
            "View Factsheet" +
            "</button>"
        ).show();

        updateActionButtonRow();
    };

    $(document).on("click", "[data-factsheet-slum]", function () {
        Slum.prototype.factsheet_click(this, $(this).data("factsheet-slum"));
    });

    Slum.prototype.factsheet_click = function (element, slum_id) {
        var turn = ++rimTurn;

        if (!rimViewer) { rimViewer = FactsheetViewer.create(document.getElementById("rimPreviewBody")); }

        $("#rimPreviewModal").fadeIn();
        $("#rimDownloadForm").attr("data-slum-id", slum_id);
        $("#rimPreviewNote").text("The preview is the factsheet as the PDF prints it, page for page. The PDF may take 2\u20133 minutes; Download PDF becomes active when it is ready.");

        $("#rimDownloadBtn")
            .prop("disabled", true)
            .css("opacity", "0.6")
            .text("Generating PDF...")
            .removeAttr("data-slum-id");

        /* Preview; when it fails the viewer says so in its pane */
        rimViewer.load("/reports/preview-rim-factsheet/" + slum_id + "/").catch(function (err) { console.error(err); });

        /* PDF generation. An answer for a factsheet that has been closed, or replaced by another slum's, is dropped. */
        fetch("/reports/api/rim_factsheet_generation/" + slum_id + "/")
            .then(function (res) {
                if (turn !== rimTurn) { return; }
                if (res.status === 405) { throw new Error("Please fill RIM form or sync data."); }
                if (res.status === 406) { throw new Error("RIM data not found."); }
                if (res.status !== 202) { throw new Error("The PDF could not be made. Close the factsheet and open it again to retry."); }
                $("#rimDownloadBtn")
                    .prop("disabled", false)
                    .css("opacity", "1")
                    .text("Download PDF")
                    .attr("data-slum-id", slum_id);
            })
            .catch(function (err) {
                console.error(err);
                if (turn !== rimTurn) { return; }
                $("#rimDownloadBtn").text("PDF not available");
                $("#rimPreviewNote").text(err instanceof TypeError ? "The server could not be reached. Close the factsheet and open it again to retry." : err.message);
            });
    };

    Slum.prototype.setListeners = function () {
        _super.prototype.setListeners.call(this);
        var _this = this;

        this.shape.on({
            click: function (event) {
                areaLevelLeft();
                /* Hide legend when entering slum view */
                if (legendControl) { map.removeControl(legendControl); }

                if (objBreadcrumb.val.length < 2) {
                    /* Navigate via datatable */
                    $("#datatable_filter").find("input").val(_this.name).trigger("keyup");
                    $("#datatable").find("tbody>tr>td>div>span:contains(" + _this.name + ")").trigger("click");
                } else {
                    if (event !== undefined) { slum_data_fetch(_this.slumId); }
                }

                _super.prototype.event_onClick.call(_this);
                _super.prototype.show.call(_this);
                fitWhole(_this.shape.getBounds(), SLUM_MAX_ZOOM);

                /* Check factsheet availability using the already-loaded slum status.
                   This avoids a second /component/get_component/ request on click. */
                var skipStatuses = ["inactive", "sra", "road_widening"];
                if (skipStatuses.includes(_this.current_status)) {
                    /* Ensure right panel, factsheet and sponsor shadow are all hidden */
                    $("#right-panel").removeClass("active");
                    clearActionButtons();
                    $("#household-search-wrapper").hide();
                    $("#sponsor-pinned").hide();
                    $("#compochk_refresh").html("");
                    $("#compochk").html("");
                } else {
                    _this._loadFactsheetBtn(_this.slumId);
                }
            }
        });
    };

    return Slum;
}(Polygon));


/* ── ElectoralWard ───────────────────────────────────────────────────────── */
var ElectoralWard = (function (_super) {
    __extends(ElectoralWard, _super);

    function ElectoralWard(obj_data) {
        _super.call(this, obj_data);
    }

    ElectoralWard.prototype.setListeners = function () {
        _super.prototype.setListeners.call(this);
        var _this = this;

        this.shape.on({
            click: function () {
                _super.prototype.event_onClick.call(_this);
                _super.prototype.show.call(_this);
                $.each(
                    parse_data[objBreadcrumb.val[0]]["content"][_this.name]["content"],
                    function (k, v) { v.obj.show(); }
                );
                fitWhole(_this.shape.getBounds());
                areaLevelShown("ew", _this.id);
            }
        });
    };

    return ElectoralWard;
}(Polygon));


/* ── AdministrativeWard ──────────────────────────────────────────────────── */
var AdministrativeWard = (function (_super) {
    __extends(AdministrativeWard, _super);

    function AdministrativeWard(obj_data) {
        _super.call(this, obj_data);
        _super.prototype.show.call(this);
    }

    AdministrativeWard.prototype.setListeners = function () {
        _super.prototype.setListeners.call(this);
        var _this = this;

        this.shape.on({
            click: function () {
                _super.prototype.event_onClick.call(_this);
                $.each(parse_data[_this.name]["content"], function (k, v) {
                    v.obj.show();
                    $.each(v["content"], function (key, val) { val.obj.show(); });
                });
                fitWhole(_this.shape.getBounds());
                areaLevelShown("aw", _this.id);
            }
        });
    };

    return AdministrativeWard;
}(Polygon));


/* ── City (dummy top-level object) ──────────────────────────────────────── */
var City = (function () {
    function City(name) {
        this.name = name;
        this.shape = { click: this.click };
    }

    City.prototype.click = function () {
        $("#right-panel").removeClass("active");
        clearActionButtons();
        $("#compochk").html("");
        $("#household-search-wrapper").hide();
        $("#sponsor-pinned").hide();
        $(".overlay").show();

        $.each(arr_poly_disp, function (k, v) { map.removeLayer(v.shape); });
        arr_poly_disp = [];

        $.each(parse_data, function (key, value) {
            value.obj.show();
            $.each(value["content"], function (k1, v1) {
                $.each(v1["content"], function (k2, v2) { v2.obj.show(); });
            });
        });

        showCity();
        $("#maphead").html("");
        $("#mapdesc").html("");
        $("#wdhead").html("");
        $("#wdaddress").html("");
        $("#wdofficer").html("");
        $(".overlay").hide();
        areaLevelShown("city", Number($("#city_id").val()));
    };

    return City;
}());


/* ── RIM Modal: close on X, backdrop click or Escape ──────────────────────── */
function closeRimPreview() {
    rimTurn += 1;
    $("#rimPreviewModal").hide();
    if (rimViewer) { rimViewer.clear(); }
    /* The class alone shows and hides the form: an inline display:none would keep it shut the next time. */
    $("#rimDownloadForm").removeClass("show");
    $("#rimOTPSection").hide();
}

$(document).on("click", ".rim-close", closeRimPreview);

$(document).on("click", "#rimPreviewModal", function (e) {
    if (e.target.id === "rimPreviewModal") { closeRimPreview(); }
});

$(document).on("keydown", function (e) {
    if (e.key === "Escape" && $("#rimPreviewModal").is(":visible")) { closeRimPreview(); }
});


/* ── Download PDF button: toggle OTP form ────────────────────────────────── */
$(document).on("click", "#rimDownloadBtn", function () {
    var slumId = $(this).attr("data-slum-id");
    if (!slumId || $(this).prop("disabled")) return;
    $("#rimDownloadForm").toggleClass("show").attr("data-slum-id", slumId);
});

$(document).on("click", "#rimFormClose", function () {
    $("#rimDownloadForm").removeClass("show");
});

$(document).on("click", function (e) {
    if (!$(e.target).closest("#rimDownloadForm, #rimDownloadBtn").length) {
        $("#rimDownloadForm").removeClass("show");
    }
});

/* ── Send OTP ─────────────────────────────────────────────────────────────── */
var _otpCountdownTimer = null;

function startResendCountdown(btn, seconds) {
    if (_otpCountdownTimer) { clearInterval(_otpCountdownTimer); }
    var remaining = seconds;
    btn.disabled = true;
    btn.textContent = "Resend OTP in " + remaining + "s";
    _otpCountdownTimer = setInterval(function () {
        remaining--;
        if (remaining <= 0) {
            clearInterval(_otpCountdownTimer);
            _otpCountdownTimer = null;
            btn.disabled = false;
            btn.textContent = "Send OTP";
        } else {
            btn.textContent = "Resend OTP in " + remaining + "s";
        }
    }, 1000);
}

function _showOtpInlineError(msg) {
    var existing = document.getElementById("otp-inline-error");
    if (existing) existing.remove();
    var errDiv = document.createElement("div");
    errDiv.id = "otp-inline-error";
    errDiv.style.cssText = "color:#c0392b;font-size:12px;margin-top:4px;";
    errDiv.textContent = msg;
    var sendBtn = document.getElementById("rimSendOTP");
    if (sendBtn && sendBtn.parentNode) {
        sendBtn.parentNode.insertBefore(errDiv, sendBtn.nextSibling);
    }
}

$(document).on("click", "#rimSendOTP", function () {
    var btn = this;
    var name = $("#rimName").val().trim();
    var email = $("#rimEmail").val().trim();
    var mobile = $("#rimMobile").val().trim();
    var slumId = $("#rimDownloadForm").attr("data-slum-id");

    /* ── Validations ── */
    if (!name) { _showOtpInlineError("Please enter your name."); return; }
    if (!email) { _showOtpInlineError("Please enter your email."); return; }

    var emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
    if (!emailRegex.test(email)) {
        _showOtpInlineError("Please enter a valid email address.");
        return;
    }
    if (!mobile || mobile.length !== 10) {
        _showOtpInlineError("Enter valid 10 digit mobile number.");
        return;
    }

    /* ── Sending state ── */
    var originalText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Sending OTP…";

    /* ── Clear previous errors ── */
    var existing = document.getElementById("otp-inline-error");
    if (existing) existing.remove();

    fetch("/helpers/api/send-otp/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrftoken
        },
        body: JSON.stringify({
            email: email,
            mobile: mobile,
            task: "FACTSHEET_DOWNLOAD",
            slum_id: slumId
        })
    })
        .then(function (res) { return res.json(); })
        .then(function (data) {
            if (data.status === "otp_sent") {
                $("#rimOTPSection").show();
                startResendCountdown(btn, 30);
            } else if (data.status === "wait") {
                btn.disabled = false;
                btn.textContent = originalText;
                _showOtpInlineError(data.message || "Please wait before requesting another OTP.");
            } else {
                btn.disabled = false;
                btn.textContent = originalText;
                _showOtpInlineError("Failed to send OTP. Please try again.");
            }
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = originalText;
            _showOtpInlineError("Network error. Please try again.");
        });
});

/* ── Verify OTP and trigger download ─────────────────────────────────────── */
$(document).on("click", "#rimVerifyOTP", function () {
    var btn = this;
    var otp = $("#rimOTP").val().trim();
    var name = $("#rimName").val().trim();
    var email = $("#rimEmail").val().trim();
    var mobile = $("#rimMobile").val().trim();
    var slumId = $("#rimDownloadForm").attr("data-slum-id");

    if (!otp) { _showOtpInlineError("Please enter OTP."); return; }
    if (!slumId) { _showOtpInlineError("Session expired. Please reopen the form."); return; }

    var originalText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Verifying…";

    fetch("/helpers/api/verify-otp/", {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrftoken
        },
        body: JSON.stringify({
            name: name,
            email: email,
            mobile: mobile,
            otp: otp,
            task: "FACTSHEET_DOWNLOAD",
            slum_id: slumId
        })
    })
        .then(function (res) { return res.json(); })
        .then(function (data) {
            if (data.status === "verified") {
                window.location.href = "/reports/api/rim_factsheet_pdf_fetch/" + slumId + "/";
            } else if (data.status === "blocked") {
                btn.disabled = false;
                btn.textContent = originalText;
                _showOtpInlineError("Too many attempts. Please request a new OTP.");
            } else {
                btn.disabled = false;
                btn.textContent = originalText;
                _showOtpInlineError("Invalid OTP. Please try again.");
            }
        })
        .catch(function () {
            btn.disabled = false;
            btn.textContent = originalText;
            _showOtpInlineError("Network error. Please try again.");
        });
});
