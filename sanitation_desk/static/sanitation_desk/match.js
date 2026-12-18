/* How the desk compares house and challan numbers: the whole number, never a part of it.
   Spaces and leading zeros do not count and letters are compared in capitals, so 0042 is 42 and 12a is 12A,
   while 42 is never 142 or 420. The same rule as mastersheet's normalize_household_number on the server. */
(function (root) {
  function houseKey(value) {
    var text = String(value === null || value === undefined ? "" : value).replace(/\s+/g, "").toUpperCase();
    if (!text) return "";
    var stripped = text.replace(/^0+/, "");
    return stripped || "0";
  }
  function searchKeys(text) {
    var keys = [];
    String(text || "").split(/[\s,;]+/).forEach(function (part) {
      var key = houseKey(part);
      if (key && keys.indexOf(key) < 0) keys.push(key);
    });
    return keys;
  }
  function matches(keys, value) {
    return !keys.length || keys.indexOf(houseKey(value)) >= 0;
  }
  var api = { houseKey: houseKey, searchKeys: searchKeys, matches: matches };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SDMatch = api;
})(this);
