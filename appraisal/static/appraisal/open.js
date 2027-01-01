/* The two pages before a visit. Link page: takes the secret after "#" out of the address bar at once and asks the server
   where to go. Password page: shows or hides what is typed. */
(function () {
  "use strict";
  var typed = document.getElementById("ap-password");
  if (typed) {
    document.getElementById("ap-show").addEventListener("change", function () { typed.type = this.checked ? "text" : "password"; });
    return;
  }

  var secret = window.location.hash.slice(1);
  window.history.replaceState(null, "", window.location.pathname);

  function show(id) {
    document.getElementById("ap-opening").hidden = true;
    document.getElementById(id).hidden = false;
  }

  if (!secret) { show("ap-bad"); return; }
  fetch(window.location.pathname, {
    method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json"}, body: JSON.stringify({token: secret})
  }).then(function (response) { return response.json(); }).then(function (found) {
    if (found.go) window.location.replace(found.go);
    else show(found.error === "other_user" ? "ap-other" : "ap-bad");
  }).catch(function () { show("ap-bad"); });
}());
