/* Paper bill collected, payment date and notes on a bill's page (partials/marks.html). The server checks every mark. */
(function () {
  "use strict";
  var box = document.getElementById("inv-marks");
  if (!box) { return; }
  var current = JSON.parse(document.getElementById("mk-data").textContent), busy = false;

  function byId(id) { return document.getElementById("mk-" + id); }

  function shown(iso) { return iso.split("-").reverse().join("-"); }

  function today() {
    var now = new Date();
    return now.getFullYear() + "-" + ("0" + (now.getMonth() + 1)).slice(-2) + "-" + ("0" + now.getDate()).slice(-2);
  }

  function say(text, bad) {
    byId("message").textContent = text || "";
    byId("message").classList.toggle("is-bad", !!bad);
  }

  function noteRow(note) {
    var row = document.createElement("li"), text = document.createElement("p"), who = document.createElement("span");
    text.textContent = note.text;
    who.className = "inv-muted";
    who.textContent = note.by + ", " + note.at;
    row.appendChild(text);
    row.appendChild(who);
    return row;
  }

  function draw() {
    box.hidden = !current;
    if (!current) { return; }
    Array.prototype.forEach.call(document.querySelectorAll("[data-bill-badges]"), function (place) {
      while (place.firstChild) { place.removeChild(place.firstChild); }
      current.marks.badges.forEach(function (badge) {
        var node = document.createElement("span");
        node.className = "inv-badge inv-badge--" + badge.tone;
        node.textContent = badge.text;
        place.appendChild(node);
      });
    });
    var marks = current.marks, paid = current.status === "paid", superuser = box.hasAttribute("data-superuser");
    byId("collected").textContent = marks.collected ? "Collected. Marked by " + marks.collected_by + ", " + marks.collected_on + "." :
      marks.can_collect ? "Not collected yet." : "The paper bill is marked on an entered or paid bill.";
    byId("collect").hidden = !marks.can_collect;
    byId("collect").textContent = marks.collected ? "Not collected" : "Mark paper bill collected";
    byId("paid").textContent = marks.payment_date ? "Paid on " + shown(marks.payment_date) + "." :
      paid ? "Paid, payment date not given." : current.status === "entered" ? "Not paid." : "";
    byId("pay").hidden = !!marks.payment_stop;
    if (marks.payment_stop) { byId("paid").textContent = (byId("paid").textContent + " " + marks.payment_stop + ".").trim(); }
    if (byId("day").getAttribute("data-from") !== marks.payment_date) {
      byId("day").value = marks.payment_date;
      byId("day").setAttribute("data-from", marks.payment_date);
    }
    byId("day").min = marks.bill_date;
    byId("day").max = today();
    byId("day-clear").hidden = !marks.payment_date;
    byId("pay-note").textContent = paid ? "Not compulsory. It can be corrected later; every change stays in the history." :
      "Not compulsory. Saving the date also marks the bill paid and locks it.";
    byId("unpay").hidden = !(superuser && marks.can_unpay);
    byId("why").hidden = !marks.payment_date && byId("unpay").hidden;
    byId("reason").placeholder = byId("unpay").hidden ? "Not compulsory" : "Needed only to take the bill out of paid";
    while (byId("notes").firstChild) { byId("notes").removeChild(byId("notes").firstChild); }
    marks.notes.forEach(function (note) { byId("notes").appendChild(noteRow(note)); });
  }

  function send(data, done, after) {
    if (busy || !current) { return; }
    busy = true;
    say("Saving...");
    fetch(box.getAttribute("data-url").replace("/0/", "/" + encodeURIComponent(current.id) + "/"), {
      method: "POST", credentials: "same-origin", body: JSON.stringify(data),
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "XMLHttpRequest",
                 "X-CSRFToken": box.getAttribute("data-token") }
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (answer) {
        if (!response.ok || !answer.invoice) {
          throw new Error(answer.error || "Nothing was saved. Reload the page and try again.");
        }
        return answer.invoice;
      });
    }, function () { throw new Error("The server could not be reached. Nothing was saved; try again."); }).then(function (invoice) {
      busy = false;
      current = invoice;
      if (after) { after(); }
      byId("reason").value = "";
      draw();
      say(done);
      document.dispatchEvent(new CustomEvent("invoice-marked", { detail: invoice }));
      if (box.hasAttribute("data-reload") && !byId("note").value.trim()) { window.location.reload(); }
    }).catch(function (error) { busy = false; say(error.message, true); });
  }

  function free() { return document.dispatchEvent(new CustomEvent("invoice-paying", { cancelable: true })); }

  byId("collect").addEventListener("click", function () {
    send({ action: current.marks.collected ? "uncollect" : "collected" }, current.marks.collected ? "Marked as not collected." : "Paper bill collected.");
  });
  byId("day-save").addEventListener("click", function () {
    var day = byId("day").value;
    if (!day) { say("Pick the payment date.", true); return; }
    if (!free()) { return; }
    if (current.status === "entered" && !window.confirm("Save " + shown(day) + " as the payment date? The bill is then marked paid and locked; " +
        "only an administrator can take it out of paid.")) { return; }
    send({ action: "payment", day: day, reason: byId("reason").value }, "Payment date saved.");
  });
  byId("day-clear").addEventListener("click", function () {
    if (window.confirm("Remove the payment date? The bill stays paid.")) {
      send({ action: "no_payment", reason: byId("reason").value }, "Payment date removed; the bill stays paid.");
    }
  });
  byId("unpay").addEventListener("click", function () {
    if (byId("reason").value.trim().length < 10) {
      say("Write why the bill is taken out of paid (at least 10 characters).", true);
      byId("reason").focus();
      return;
    }
    if (window.confirm("Take this bill out of paid? It can be changed again and its payment date goes.")) {
      send({ action: "unpaid", reason: byId("reason").value }, "Taken out of paid.");
    }
  });
  byId("note-add").addEventListener("click", function () {
    if (!byId("note").value.trim()) { say("Write the note first.", true); byId("note").focus(); return; }
    send({ action: "note", text: byId("note").value }, "Note added.", function () { byId("note").value = ""; });
  });
  document.addEventListener("invoice-saved", function (event) { current = event.detail; draw(); });
  draw();
}());
