// Run by sanitation_desk/tests/test_js.py with node. Exits non-zero on the first failure.
const assert = require("assert");
const M = require("../../static/sanitation_desk/match.js");

const same = (a, b) => assert.strictEqual(M.houseKey(a), M.houseKey(b), a + " should equal " + b);
const differ = (a, b) => assert.notStrictEqual(M.houseKey(a), M.houseKey(b), a + " should differ from " + b);
same("42", "0042"); same(" 42 ", "42"); same("12a", "12A"); same("0", "000"); 
differ("42", "142"); differ("42", "420"); differ("12A", "12"); differ("0", "");

assert.deepStrictEqual(M.searchKeys(""), []);
assert.deepStrictEqual(M.searchKeys("42, 0583\n12a\t42"), ["42", "583", "12A"]);
assert.deepStrictEqual(M.searchKeys(" ,, "), []);
assert.deepStrictEqual(M.searchKeys("12 A, 0583 0584"), ["12A", "583", "584"]);       // as the server splits them
assert.deepStrictEqual(M.searchKeys("12 a\t42 B 7"), ["12A", "42B", "7"]);

const has = (text, value) => M.matches(M.searchKeys(text), value);
assert.ok(has("42", "0042")); assert.ok(!has("42", "142")); assert.ok(!has("42", "420")); assert.ok(!has("4", "42"));
assert.ok(has("41, 42", "42")); assert.ok(has("", "anything"));
console.log("match.js: ok");
