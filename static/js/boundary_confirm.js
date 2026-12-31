/* The SweetAlerts shown before a slum boundary is replaced. Used by the KML upload page and the city page in admin. */
var BoundaryConfirm = (function () {
    var OVERALL = "the overall map";
    var SLUM_WISE = "the slum-wise layer";

    function show(options) {
        return Swal.fire($.extend({
            icon: "question",
            showCancelButton: true,
            cancelButtonText: "Cancel",
            reverseButtons: true,
            confirmButtonColor: "#3d6a96",
            cancelButtonColor: "#8a939c",
            // The admin theme sets a 10px root size, which would shrink the alert.
            willOpen: function (popup) { popup.style.fontSize = "15px"; }
        }, options)).then(function (answer) { return answer.isConfirmed; });
    }

    /** Before the upload. `here` is the place this screen saves to; `both` is the tick. */
    function beforeUpload(here, both, target) {
        var other = here === OVERALL ? SLUM_WISE : OVERALL;
        return show(both ? {
            title: "Update the boundary in both places?",
            text: "This upload will replace the slum boundary on the overall map and in the slum-wise layer.",
            confirmButtonText: "Yes, update both",
            target: target || "body"
        } : {
            icon: "warning",
            title: "Update only one place?",
            text: "Only " + here + " will change. " + other.charAt(0).toUpperCase() + other.slice(1)
                + " keeps its old boundary, so the two will be different.",
            confirmButtonText: "Yes, update only here",
            target: target || "body"
        });
    }

    /** The server found a new outline far from the old one and saved nothing yet. */
    function farAway(warnings, target) {
        var box = document.createElement("div");
        var list = document.createElement("ul");
        list.style.cssText = "text-align:left;max-height:220px;overflow-y:auto;margin:0 0 12px;padding-left:20px;";
        warnings.forEach(function (line) {
            var item = document.createElement("li");
            item.textContent = line;
            list.appendChild(item);
        });
        box.appendChild(list);
        box.appendChild(document.createTextNode("Nothing is saved yet. Is this the right file and the right slum?"));
        return show({
            icon: "warning",
            title: "The new boundary is in a different place",
            html: box,
            confirmButtonText: "Yes, it is right",
            focusCancel: true,
            target: target || "body"
        });
    }

    return { OVERALL: OVERALL, SLUM_WISE: SLUM_WISE, beforeUpload: beforeUpload, farAway: farAway };
})();
