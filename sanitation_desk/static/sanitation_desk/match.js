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
  /* Numbers are separated by commas, semicolons, tabs or new lines, or by spaces between numbers; a short letter
     part typed apart belongs to the number before it ("12 A" is 12A). Same rule as slum_view.split_numbers. */
  function splitNumbers(text) {
    var numbers = [];
    String(text || "").split(/[,;\t\r\n]+/).forEach(function (piece) {
      var tokens = piece.split(/\s+/).filter(Boolean);
      tokens.forEach(function (token, index) {
        if (index && /^[A-Za-z]{1,2}$/.test(token) && /\d$/.test(numbers[numbers.length - 1])) numbers[numbers.length - 1] += token;
        else numbers.push(token);
      });
    });
    return numbers;
  }
  function searchKeys(text) {
    var keys = [];
    splitNumbers(text).forEach(function (part) {
      var key = houseKey(part);
      if (key && keys.indexOf(key) < 0) keys.push(key);
    });
    return keys;
  }
  function matches(keys, value) {
    return !keys.length || keys.indexOf(houseKey(value)) >= 0;
  }
  var api = { houseKey: houseKey, splitNumbers: splitNumbers, searchKeys: searchKeys, matches: matches };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SDMatch = api;
})(this);
