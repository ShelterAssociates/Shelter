/* Finds a name in the list of colleagues and shows which one is picked. Without it the whole list still works. */
(function () {
  "use strict";
  var find = document.getElementById("ap-find"), list = document.getElementById("ap-choose");
  if (!find || !list) return;
  var rows = Array.prototype.slice.call(list.querySelectorAll(".ap-choice"));
  var teams = Array.prototype.slice.call(list.querySelectorAll("fieldset"));

  function mark() { rows.forEach(function (row) { row.classList.toggle("is-picked", row.querySelector("input").checked); }); }

  find.hidden = false;
  find.querySelector("input").addEventListener("input", function (event) {
    var text = event.target.value.trim().toLowerCase(), found = 0;
    rows.forEach(function (row) {
      row.hidden = row.textContent.toLowerCase().indexOf(text) < 0;
      /* Nobody is sent who is not on the screen. */
      if (row.hidden) row.querySelector("input").checked = false; else found += 1;
    });
    teams.forEach(function (team) { team.hidden = !team.querySelector(".ap-choice:not([hidden])"); });
    document.getElementById("ap-nobody").hidden = found > 0;
    mark();
  });
  list.addEventListener("change", mark);
  mark();
}());
