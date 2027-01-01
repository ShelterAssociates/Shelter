/* Runs the real "Households served" rule of the Material Delivery Register on made-up cases (see compare.py).
 *   TZ=Asia/Kolkata NODE_PATH=<openchs-android>/node_modules node run_rule.js <form export.json> < cases.json
 * Prints, per case, {house: the rule's reason or null}. */
const fs = require("fs"), moment = require("moment");
const RULE = "7f153327-8ded-47f7-9820-60d9832c28a8";
const form = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const text = form.formElementGroups.reduce((all, group) => all.concat(group.formElements), []).find((one) => one.uuid === RULE).rule;
const rule = eval("(" + text.replace(/^\s*['"]use strict['"];/, "").trim().replace(/;$/, "") + ")");
class FormElementStatus { constructor(uuid, visibility, value, skip, errors, show) { Object.assign(this, { uuid, visibility, value, validationErrors: errors || [], answersToShow: show }); } }
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const answers = (record, observations) => Object.assign(record, {
  getObservationValue: (name) => { const v = observations[name]; return typeof v === "string" && DAY.test(v) ? new Date(v + "T00:00:00+05:30") : v; },
  getObservationReadableValue: (name) => observations[name] });
const challan = (one) => answers({ uuid: one.ID, voided: one.Voided, firstName: one.observations["First name"], createdByUUID: one.saved === false ? null : "user" }, one.observations);
const house = (uuid, observations) => ({ uuid, voided: false, nameString: uuid, enrolments: [{ voided: false, program: { name: "Sanitation program" }, encounters: observations ? [
  answers({ voided: false, encounterDateTime: new Date("2026-12-30T10:00:00+05:30"), encounterType: { name: "Toilet Material & Construction Tracking" } }, observations)] : [] }] });
const result = JSON.parse(fs.readFileSync(0, "utf8")).map((one) => {
  const uuids = Object.keys(one.houses), own = JSON.parse(JSON.stringify(one.challan));
  own.observations["Households served"] = uuids;      // every house selected: the rule then says its reason for each
  const entity = challan(own), registers = one.others.map(challan).concat([entity]), houses = uuids.map((uuid) => house(uuid, one.houses[uuid]));
  const status = rule({ params: { entity, formElement: { uuid: RULE }, myUserGroups: [], services: { individualService: {
    getSubjectsInLocation: (at, type) => type === "Household" ? houses : registers } } }, imports: { moment, rulesConfig: { FormElementStatus } } });
  if (!status.visibility) throw new Error("the question is hidden: not a case");
  const reasons = {};
  uuids.forEach((uuid) => { reasons[uuid] = null; });
  status.validationErrors.forEach((error) => { reasons[error.split(": ")[0]] = error.slice(error.indexOf(": ") + 2); });
  uuids.forEach((uuid) => { if (!status.answersToShow.includes(uuid)) throw new Error("not shown"); });
  return reasons;
});
console.log(JSON.stringify(result));
