/* Slum picker for the donor report screens: type part of a name, pick from the answers, see the chosen
 * slums as a list with a remove button each. Used by tab.js (new donor project) and editor.js (project
 * settings). The server only answers slums of the user's cities. Names are set with textContent.
 *
 *   <div class="dsp" data-url="/reports/donor-report/slums/">
 *     <input class="dsp-search"> <ul class="dsp-results" hidden></ul> <ul class="dsp-chosen"></ul>
 *   </div>
 */
(function () {
  "use strict";

  function chosenItem(slum) {
    var item = document.createElement("li");
    var name = document.createElement("span");
    var remove = document.createElement("button");
    item.dataset.id = slum.id;
    name.textContent = slum.name;
    remove.type = "button";
    remove.className = "dsp-remove";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", "Remove " + slum.name);
    item.append(name, remove);
    return item;
  }

  window.donorSlumPicker = function (root) {
    var input = root.querySelector(".dsp-search");
    var results = root.querySelector(".dsp-results");
    var chosen = root.querySelector(".dsp-chosen");
    var timer = null;

    function ids() {
      return Array.prototype.map.call(chosen.querySelectorAll("[data-id]"), function (item) { return Number(item.dataset.id); });
    }

    function show(slums) {
      var taken = ids();
      var rows = slums.filter(function (slum) { return taken.indexOf(slum.id) < 0; }).map(function (slum) {
        var item = document.createElement("li");
        var pick = document.createElement("button");
        pick.type = "button";
        pick.textContent = slum.name + (slum.city ? " · " + slum.city : "");
        pick.addEventListener("click", function () {
          chosen.appendChild(chosenItem(slum));
          input.value = "";
          results.hidden = true;
          input.focus();
        });
        item.appendChild(pick);
        return item;
      });
      if (!rows.length) {
        var none = document.createElement("li");
        none.className = "dsp-none";
        none.textContent = "No slum with that name.";
        rows = [none];
      }
      results.replaceChildren.apply(results, rows);
      results.hidden = false;
    }

    input.addEventListener("input", function () {
      window.clearTimeout(timer);
      var text = input.value.trim();
      if (!text) {
        results.hidden = true;
        return;
      }
      timer = window.setTimeout(function () {
        fetch(root.dataset.url + "?q=" + encodeURIComponent(text), { credentials: "same-origin" })
          .then(function (answer) { return answer.ok ? answer.json() : { slums: [] }; })
          .then(function (body) { if (input.value.trim() === text) show(body.slums); })
          .catch(function () { results.hidden = true; });
      }, 250);
    });
    input.addEventListener("keydown", function (event) {
      if (event.key === "Escape") results.hidden = true;
      if (event.key === "Enter") event.preventDefault();
    });
    chosen.addEventListener("click", function (event) {
      if (event.target.classList.contains("dsp-remove")) event.target.closest("li").remove();
    });

    return { ids: ids };
  };
})();
