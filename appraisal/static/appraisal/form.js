/* The appraisal form: one question per screen, for the person, for a senior (data.checker) and for a colleague who gives
   360 feedback (data.rater). In a round where everybody evaluates together (data.together) a picked answer can have a
   comment. All questions come with the page, so Next never waits for the network.
   Each answer is saved by itself; one that could not be sent stays on this phone and is tried again until it arrives.
   The server checks every rule again (services/rules.py, services/answers.py). */
(function () {
  "use strict";

  var data = JSON.parse(document.getElementById("ap-data").textContent);
  var language = data.language;
  var PICK = {scale: true, yes_no: true, choice: true};
  var END = "end";
  var SAVE_WAIT = 700, RETRY_WAIT = 4000;
  var STORE = "appraisal:" + data.urls.save;
  var byCode = {};
  data.questions.forEach(function (question) { byCode[question.code] = question; });
  var here = null;          // code of the question on the screen, or END
  var waiting = {};         // code -> what still has to reach the server
  var refused = {};         // code -> why the server said no
  var drafts = {};          // code -> something typed that cannot be saved: {text, why}
  var before = {};          // code -> the text "I cannot say" took away; unticking it brings that back
  var lastSaid = null, movedAt = 0;
  var timer = null, sending = false, leaving = false, unloading = false;
  var END_FIELDS = data.rater ? ["good", "better"] : ["usesOverall", "overall", "person", "office"];
  var NOT_SAID = data.checker || data.rater ? "cannot_say" : "does_not_apply";
  var endBase = JSON.stringify(data.end || null);   // the last page as the server has it
  var box = document.getElementById("ap-question");
  var grid = document.getElementById("ap-grid"), sure = document.getElementById("ap-sure");

  // ---------------------------------------------------------------- small helpers

  function byId(id) { return document.getElementById(id); }

  function word(name, values) {
    var text = (data.words[language] || data.words.en)[name] || data.words.en[name] || "";
    Object.keys(values || {}).forEach(function (key) { text = text.split("{" + key + "}").join(values[key]); });
    return text;
  }

  function said(question, name) { return question[name + "_" + language] || question[name] || ""; }

  function make(tag, attributes, children) {
    var node = document.createElement(tag);
    Object.keys(attributes || {}).forEach(function (key) {
      var value = attributes[key];
      if (value === false || value === null || value === undefined) return;
      if (key === "text") node.textContent = value;
      else if (key === "on") Object.keys(value).forEach(function (name) { node.addEventListener(name, value[name]); });
      else if (key === "value" || key === "checked" || key === "disabled") node[key] = value;
      else node.setAttribute(key, value === true ? "" : value);
    });
    (children || []).forEach(function (child) { if (child) node.appendChild(child); });
    return node;
  }

  /* Replaces what is inside; written out because replaceChildren is missing on older phones. */
  function fill(node, children) {
    while (node.firstChild) node.removeChild(node.firstChild);
    children.forEach(function (child) { if (child) node.appendChild(child); });
  }

  function answer(code) { return data.answers[code] || {value: "", na: false, note: "", agreed: false, locked: false}; }
  function isFilled(code) { var row = answer(code); return !drafts[code] && (row.na || row.value.trim() !== ""); }
  function endOf(found) { var copy = {}; END_FIELDS.forEach(function (name) { copy[name] = found[name]; }); return copy; }
  function isToMark(question) { return !data.checker || question.asked !== "person"; }

  // ---------------------------------------------------------------- condition rules (as services/rules.py)

  function number(text) { return text === "" || text === null || isNaN(Number(text)) ? null : Number(text); }

  function rank(question, value) {
    if (PICK[question.kind]) {
      if (question.ranks && question.ranks[value] !== undefined) return question.ranks[value];
      var option = question.options.filter(function (one) { return one.code === value; })[0];
      return option && option.points !== undefined ? Number(option.points) : number(value);
    }
    return question.kind === "date" ? String(value) : number(value);
  }

  function met(source, value, rule) {
    if (value === undefined || value === "") return false;
    if (rule.test === "answered") return true;
    if (rule.test === "eq" || rule.test === "ne") {
      var same = value.trim().toLowerCase() === String(rule.value).trim().toLowerCase() ||
        (source.kind === "number" && number(value) !== null && number(value) === number(rule.value));
      return rule.test === "eq" ? same : !same;
    }
    var left = rank(source, value), right = rank(source, rule.value);
    if (left === null || right === null || typeof left !== typeof right) return false;
    return {gt: left > right, gte: left >= right, lt: left < right, lte: left <= right}[rule.test];
  }

  function valueFor(question) {
    var row = data.checker && question.asked !== "checkers" ? data.own[question.code] : data.answers[question.code];
    return row && !row.na && row.value !== "" ? row.value : undefined;
  }

  /* Questions that show now, in order. A hidden one counts as not answered. */
  function shown() {
    var found = {};
    return data.questions.filter(function (question) {
      var results = question.rules.map(function (rule) {
        return Boolean(found[rule.source]) && met(byCode[rule.source], valueFor(byCode[rule.source]), rule);
      });
      var show = !results.length || (question.match === "any" ? results.some(Boolean) : results.every(Boolean));
      if (show) found[question.code] = true;
      return show;
    });
  }

  // ---------------------------------------------------------------- saving

  function say(name, bad) {
    var place = byId("ap-saved");
    lastSaid = [name, bad];
    place.textContent = name ? word(name) : "";
    place.classList.toggle("is-bad", Boolean(bad));
  }

  /* While the page is being left nothing is taken off the phone: the next page may have been made before the last save
     arrived. Each kept answer knows which saved one it changed, so an older one never overwrites a newer (pickUpKept). */
  function keepOnPhone() {
    if (unloading) return;
    try {
      if (Object.keys(waiting).length) window.localStorage.setItem(STORE, JSON.stringify(waiting));
      else window.localStorage.removeItem(STORE);
    } catch (error) { /* private window: the page itself still holds the answers */ }
  }

  function post(url, body) {
    return fetch(url, {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (found) {
          if (response.status >= 500) throw new Error("server");
          /* Anything but a plain yes or no: signed out, or not this person's form any more. The answers stay on the phone. */
          if (!response.ok && found.error !== "refused") { leaving = true; window.location.href = data.urls.home; throw new Error("signed out"); }
          if (found.name === "no_sent" || found.name === "no_closed") { leaving = true; window.location.reload(); throw new Error("over"); }
          return {ok: response.ok, found: found};
        });
      });
  }

  function later(wait) { window.clearTimeout(timer); timer = window.setTimeout(function () { flush().catch(function () {}); }, wait); }

  /* Sends what is waiting, one after the other. Resolves when nothing is left; rejects when the network is away. */
  function flush() {
    window.clearTimeout(timer);
    if (sending) return sending;
    /* In the order of the form, because a question can depend on an answer that is waiting too. */
    var code = data.questions.map(function (question) { return question.code; }).concat([END]).filter(function (one) { return waiting[one]; })[0];
    if (!code) { return Promise.resolve(); }
    var body = waiting[code];
    say("saving");
    sending = post(code === END ? data.urls.end : data.urls.save, body).then(function (result) {
      sending = false;
      if (waiting[code] === body) delete waiting[code];
      if (!result.ok) {
        say(null);
        if (result.found.answers) { newest(result.found); return flush(); }
        refused[code] = result.found.text || word("error_any");
        if (here === code) problem(refused[code]);
      }
      else {
        delete refused[code];
        if (code === END) endBase = JSON.stringify(endOf(body));
        else if (result.found.answer && result.found.answer.locked) { data.answers[code] = result.found.answer; if (here === code) draw(); }
        else if (data.answers[code]) data.answers[code].saved = result.found.answer ? result.found.answer.saved : "";
        if (waiting[code]) waiting[code].base = code === END ? endBase : answer(code).saved || "";
        if (drafts[here]) say("wrong_now", true); else say("saved");
      }
      keepOnPhone();
      return flush();
    }, function (error) {
      sending = false;
      if (!leaving) { say("not_saved", true); later(RETRY_WAIT); }
      throw error;
    });
    return sending;
  }

  /* Another tab or phone changed an answer: its newest answers replace the ones here, except what is still on its way. */
  function newest(found) {
    Object.keys(data.answers).concat(Object.keys(found.answers)).forEach(function (code) {
      if (waiting[code]) { delete waiting[code]; }
      data.answers[code] = found.answers[code] || {value: "", na: false, note: "", agreed: false, locked: false};
      delete drafts[code];
    });
    draw();
    problem(found.text);
  }

  /* A number that cannot be right: the half-typed one saved before it is taken away again, and the form waits. */
  function draft(code, text, why) {
    if (code === END) saveEnd(SAVE_WAIT); else if (answer(code).value !== "") change(code, {value: "", agreed: false}, SAVE_WAIT);
    drafts[code] = {text: text, why: why};
    say("wrong_now", true);
    problem(why);
    progress();
  }

  function put(code, body, wait) {
    unloading = false;
    delete drafts[code];
    body.base = code === END ? endBase : answer(code).saved || "";
    waiting[code] = body;
    delete refused[code];
    problem("");
    keepOnPhone();
    if (wait) { say("saving"); later(wait); } else flush().catch(function () {});
  }

  function change(code, values, wait) {
    var row = data.answers[code] = Object.assign({}, answer(code), values);
    put(code, {code: code, value: row.value, na: row.na, note: row.note, agreed: row.agreed}, data.lockEach ? SAVE_WAIT : wait);
    progress();
  }

  /* One digit for every digit, whatever keyboard it came from. */
  function plainDigits(text) { return text.replace(/[०-९]/g, function (one) { return String(one.charCodeAt(0) - 0x966); }); }

  function dayWords(text) {
    var parts = /^(\d{4})-(\d\d)-(\d\d)$/.exec(text);
    return parts ? Number(parts[3]) + " " + (data.months[language] || data.months.en)[Number(parts[2]) - 1] + " " + parts[1] : text;
  }

  function problem(text) {
    var place = byId("ap-problem");
    if (place) { place.textContent = text || ""; place.hidden = !text; }
  }

  // ---------------------------------------------------------------- one question

  function optionWords(question, value) {
    var option = question.options.filter(function (one) { return one.code === value; })[0];
    return option ? (option[language] || option.en) : value;
  }

  function inWords(question, row) {
    if (!row || (!row.na && row.value === "")) return word("no_answer");
    if (row.na) return word("not_applied");
    return PICK[question.kind] ? optionWords(question, row.value) : question.kind === "date" ? dayWords(row.value) : row.value;
  }

  function choices(question, row, locked, heading) {
    var name = "answer-" + question.code;
    var list = question.options.map(function (option) {
      return {value: option.code, text: option[language] || option.en, small: data.checker ? word(option.points === 1 ? "point" : "points", {n: option.points}) : ""};
    });
    if (question.na) list.push({value: null, text: word(NOT_SAID), small: ""});
    return make("fieldset", {"class": "ap-choices"}, [make("legend", {text: heading, "class": data.checker ? false : "ap-hidden"})].concat(list.map(function (option) {
      var picked = option.value === null ? row.na : !row.na && row.value === option.value;
      return make("label", {"class": "ap-choice" + (picked ? " is-picked" : "")}, [
        make("input", {type: "radio", name: name, checked: picked, disabled: locked, on: {change: function () {
          change(question.code, {value: option.value || "", na: option.value === null, agreed: false}, 0);
          draw("input:checked");
          if (byId("ap-why") && !answer(question.code).note) byId("ap-why").scrollIntoView({block: "nearest"});
        }}}),
        make("span", {text: option.text}), option.small ? make("small", {text: option.small}) : null]);
    })));
  }

  function notApplicable(question, row, locked) {
    if (!question.na) return null;
    return make("label", {"class": "ap-check"}, [make("input", {type: "checkbox", checked: row.na, disabled: locked, on: {change: function (event) {
      var code = question.code, on = event.target.checked;
      delete drafts[code];
      if (on && data.together) before[code] = answer(code).value;
      change(code, {na: on, value: on ? "" : before[code] || "", agreed: false}, 0); draw(".ap-check input");
    }}}), make("span", {text: word(NOT_SAID)})]);
  }

  function countLeft(node, limit, text) {
    var left = limit - Array.from(text.replace(/\r\n/g, "\n")).length;
    node.textContent = word("left_chars", {n: left});
    node.classList.toggle("is-bad", left < 0);
  }

  /* A long text grows with what is written, up to a good part of the screen; after that it scrolls. */
  function grow(node) {
    if (!data.together || !node.scrollHeight) return;
    node.style.height = "auto";
    node.style.height = node.scrollHeight + 2 + "px";
  }

  function textBox(code, field, limit, locked, label) {
    var count = make("span"), row = answer(code), started = row[field];
    if (data.readOnly) return [make("p", {"class": "ap-text ap-written", text: row[field] || word("no_answer")})];
    countLeft(count, limit, started);
    return [
      make("textarea", {"class": "ap-input" + (data.together ? " ap-long" : ""), rows: field === "note" ? 3 : 7, value: started, disabled: locked, "aria-label": label, "aria-describedby": "ap-hint ap-problem", on: {input: function (event) {
        var text = event.target.value, values = {}, length = Array.from(text).length;
        if (length > limit) event.target.value = text = Array.from(text).slice(0, limit).join("");
        countLeft(count, limit, text);
        grow(event.target);
        values[field] = text;
        if (field === "value") values.na = false;
        change(code, values, SAVE_WAIT);
        if (length > limit) problem(word("cut", {n: limit}));
      }}}),
      make("div", {"class": "ap-hint", id: "ap-hint"}, [count])];
  }

  function between(question) {
    if (question.min !== null && question.max !== null) return word("number_between", {min: question.min, max: question.max});
    if (question.min !== null) return word("number_from", {min: question.min});
    return question.max !== null ? word("number_to", {max: question.max}) : "";
  }

  function numberBox(question, row, locked, low, high, hint, label) {
    return [make("input", {"class": "ap-input", type: "text", inputmode: low !== null && low < 0 ? "text" : "decimal", value: drafts[question.code] ? drafts[question.code].text : row.value, disabled: locked, "aria-label": label, "aria-describedby": "ap-hint ap-problem", autocomplete: "off",
      on: {input: function (event) {
        var typed = event.target.value, text = plainDigits(typed.trim()), value = number(text);
        var wrong = text !== "" && (value === null || !/^-?\d+(\.\d{1,2})?$/.test(text) || (low !== null && value < low) || (high !== null && value > high));
        if (wrong) draft(question.code, typed, value === null ? word("no_number") + " " + hint : hint || word("number_to", {max: 9999999999}));
        else change(question.code, {value: text, na: false, agreed: false}, SAVE_WAIT);
      }}}), hint ? make("div", {"class": "ap-hint", id: "ap-hint"}, [make("span", {text: hint})]) : null];
  }

  function field(question, row, locked) {
    var label = said(question, "title");
    if (PICK[question.kind]) return [choices(question, row, locked, data.checker ? word("your_mark") : label)];
    if (data.checker) {
      if (!question.most) return [make("button", {type: "button", "class": "ap-button ap-wide" + (row.value ? "" : " ap-quiet"), disabled: locked, "aria-pressed": row.value ? "true" : "false",
        text: row.value ? "✓ " + word("checked") : word("mark_checked"), on: {click: function () { change(question.code, {value: row.value ? "" : "seen"}, 0); draw("[aria-pressed]"); }}})];
      return [make("p", {"class": "ap-label", text: word("your_mark")})].concat(
        numberBox(question, row, locked, 0, question.most, word("mark_out_of", {most: question.most}), word("your_mark")), [notApplicable(question, row, locked)]);
    }
    if (question.kind === "text") return textBox(question.code, "value", question.max_chars, locked, label).concat([notApplicable(question, row, locked)]);
    if (question.kind === "number") return numberBox(question, row, locked, question.min, question.max, between(question), label).concat([notApplicable(question, row, locked)]);
    return [make("input", {"class": "ap-input", type: "date", value: row.value, disabled: locked, "aria-label": label, on: {change: function (event) {
      change(question.code, {value: event.target.value, na: false}, 0); }}}), notApplicable(question, row, locked)];
  }

  function their(heading, text, note) {
    return make("div", {"class": "ap-their"}, [make("b", {text: heading}), make("p", {text: text}), note ? make("p", {text: word("remark") + ": " + note}) : null]);
  }

  /* One tap on Agree gives the same answer as the senior before, or as the person. Never filled in beforehand. */
  function agreeButton(question, row, locked) {
    var below = data.below[question.code], own = data.own[question.code];
    var source = below || (PICK[question.kind] && question.asked === "both" && own && !own.na && own.value !== "" ? own : null);
    if (!source || locked || row.value === source.value) return null;
    return make("button", {type: "button", "class": "ap-button ap-wide", text: word("agree", {answer: inWords(question, source)}), on: {click: function () {
      if (tooSoon()) return;
      change(question.code, {value: source.value, na: false, agreed: true}, 0);
      if (data.lockEach) draw(); else step(1);
    }}});
  }

  function remark(question, row, locked) {
    var below = data.below[question.code];
    var changed = below && row.value !== "" && row.value !== below.value;
    if (!changed && !row.note) {
      return locked ? null : make("button", {type: "button", "class": "ap-plain", text: word("remark_add"), on: {click: function (event) {
        var part = make("div", {}, textBox(question.code, "note", data.noteLength, false, word("remark")));
        event.target.replaceWith(part); part.firstChild.focus(); }}});
    }
    return make("div", {}, [make("p", {"class": "ap-label", id: "ap-why", text: changed ? word("remark_why", {name: below.name}) : word("remark")})]
      .concat(textBox(question.code, "note", data.noteLength, locked, word("remark"))));
  }

  /* Can be written before an answer is picked, and is saved by itself like one. */
  function comment(question, locked) {
    return make("div", {}, [make("p", {"class": "ap-label", text: word("comment")}), make("p", {"class": "ap-soft", text: word("comment_hint")})]
      .concat(textBox(question.code, "note", data.noteLength, locked, word("comment"))));
  }

  function questionParts(question, place, total) {
    var row = answer(question.code), locked = data.readOnly || row.locked;
    var below = data.checker && data.below[question.code];
    var parts = [
      make("p", {"class": "ap-step", text: word("question_of", {n: place + 1, total: total}) + (said(question, "topic") ? " · " + said(question, "topic") : "")}),
      make("h1", {"class": "ap-title", tabindex: "-1", text: said(question, "title")}),
      said(question, "text") ? make("p", {"class": "ap-text", text: said(question, "text")}) : null,
      data.checker ? null : make("p", {"class": "ap-must", text: row.locked ? word("locked") : word(question.required ? "must" : "may_skip")})];
    if (data.checker) {
      if (question.asked !== "checkers") parts.push(their(word("their_answer", {name: data.name}), inWords(question, data.own[question.code])));
      if (below) parts.push(their(word("mark_of", {name: below.name}), below.value === "seen" ? word("checked") : inWords(question, below), below.note));
      if (!isToMark(question)) return parts.concat([make("p", {"class": "ap-soft", text: word("only_read")})]);
      parts.push(agreeButton(question, row, locked));
    }
    parts = parts.concat(field(question, row, locked));
    if (data.rater && data.together && PICK[question.kind]) parts.push(comment(question, locked));
    parts.push(make("p", {"class": "ap-problem", id: "ap-problem", role: "alert", hidden: !reasonWrong(question.code), text: reasonWrong(question.code)}));
    if (data.checker) parts.push(remark(question, row, locked));
    return parts;
  }

  function reasonWrong(code) { return drafts[code] ? drafts[code].why : refused[code] || ""; }

  // ---------------------------------------------------------------- the last page

  function reasonFor(question) {
    var row = answer(question.code), below = data.checker && data.below[question.code];
    if (reasonWrong(question.code)) return reasonWrong(question.code);
    if (!isToMark(question)) return "";
    if (!isFilled(question.code)) return question.required || data.checker ? word("open_one") : "";
    if (below && !row.na && row.value !== below.value && !row.note) return word("remark_why", {name: below.name});
    return "";
  }

  function stillOpen() {
    if (data.checker && data.end.usesOverall) return [
      drafts[END] ? {why: drafts[END].why} : data.end.overall.trim() === "" ? {why: word("overall_missing")} : null,
      (data.end.person + data.end.office).trim() === "" ? {why: word("overall_remark")} : null].filter(Boolean);
    return shown().map(function (question, place) { return {question: question, place: place, why: reasonFor(question)}; })
      .filter(function (one) { return one.why; });
  }

  function saveEnd(wait) { put(END, endOf(data.end), wait); }

  function endField(name, label, rows) {
    return make("label", {}, [make("span", {"class": "ap-label", text: label}), make(rows ? "textarea" : "input", {"class": "ap-input", rows: rows || false, inputmode: rows ? false : "decimal",
      maxlength: rows ? data.noteLength : 6, value: data.end[name], disabled: data.readOnly, on: {input: function (event) {
        var text = event.target.value, value = rows ? null : number(plainDigits(text.trim()));
        var wrong = !rows && text.trim() !== "" && (value === null || value < 0 || value > 100);
        data.end[name] = wrong ? "" : rows ? text : plainDigits(text.trim());
        if (wrong) draft(END, text, word("mark_out_of", {most: 100}));
        else saveEnd(SAVE_WAIT);
        endState();
      }}})]);
  }

  function endParts() {
    var parts = [make("h1", {"class": "ap-title", text: word("last_page")})];
    if (data.checker) {
      parts.push(make("fieldset", {"class": "ap-choices"}, [make("legend", {text: word("how_mark")})].concat([["by_question", false], ["one_mark", true]].map(function (pair) {
        var picked = data.end.usesOverall === pair[1];
        return make("label", {"class": "ap-choice" + (picked ? " is-picked" : "")}, [make("input", {type: "radio", name: "how", checked: picked, disabled: data.readOnly, on: {change: function () {
          data.end.usesOverall = pair[1]; saveEnd(0); draw(); }}}), make("span", {text: word(pair[0])})]);
      }))));
      if (data.end.usesOverall) parts.push(endField("overall", word("overall_mark")));
      else if (data.belowName && !data.readOnly) parts.push(make("button", {type: "button", "class": "ap-button ap-quiet ap-wide", text: word("keep_all", {name: data.belowName}), on: {click: keepAll}}));
      parts.push(endField("person", word("remark_person", {name: data.name}), 3), endField("office", word("remark_office"), 3));
    }
    if (data.rater && data.end) {
      if (!data.readOnly) parts.push(make("p", {"class": "ap-soft", text: word("feedback_last")}));
      parts.push(endField("good", word("feedback_good"), 4), endField("better", word("feedback_better"), 4));
    }
    if (data.readOnly) return parts;
    parts.push(make("div", {id: "ap-state"}), make("p", {"class": "ap-problem", id: "ap-problem", role: "alert", hidden: !refused[END], text: refused[END] || ""}));
    parts.push(make("button", {type: "button", id: "ap-send", "class": "ap-button ap-wide", text: word("send"), on: {click: askSend}}));
    return parts;
  }

  /* What is still to do, redrawn while a senior types on the last page. */
  function endState() {
    var place = byId("ap-state"), open = stillOpen();
    if (!place) return;
    var list = open.map(function (one) {
      if (!one.question) return make("li", {"class": "ap-warn", text: one.why});
      return make("li", {}, [make("button", {type: "button", on: {click: function () { go(one.question.code, -1); }}}, [
        make("span", {text: (one.place + 1) + ". " + said(one.question, "title")}), make("small", {text: one.why})])]);
    });
    fill(place, [make("p", {text: open.length ? word(open[0].question ? "still_open" : "no_still", {n: open.length}) : word("all_done")}),
      open.length ? make("ul", {"class": "ap-todo"}, list) : null]);
    byId("ap-send").disabled = Boolean(open.length);
  }

  /* The second tap of a double tap lands on whatever has just come under the finger. */
  function tooSoon() { return Date.now() - movedAt < 350; }

  function ask(name, text, yes) {
    if (!sure.showModal) return Promise.resolve(window.confirm(word("sure_" + name) + "\n" + text));
    return new Promise(function (resolve) {
      var opened = Date.now();
      byId("ap-sure-title").textContent = word("sure_" + name);
      byId("ap-sure-text").textContent = text;
      byId("ap-sure-no").textContent = word("check_again");
      byId("ap-sure-yes").textContent = word(yes);
      sure.returnValue = "";
      byId("ap-sure-no").onclick = function () { sure.close(""); };
      byId("ap-sure-yes").onclick = function () { if (Date.now() - opened >= 500) sure.close("yes"); };
      sure.onclose = function () { resolve(sure.returnValue === "yes"); };
      sure.showModal();
      byId("ap-sure-no").focus();
    });
  }

  function keepAll() {
    ask("keep", word("keep_ask", {name: data.belowName}), "yes_keep").then(function (yes) {
      if (!yes) return;
      flush().then(function () { return post(data.urls.keep, {}); }).then(function (result) {
        if (result.ok) data.answers = result.found.answers; else problem(result.found.text || word("error_any"));
        draw(); progress();
      }).catch(function () { problem(word("not_saved")); });
    });
  }

  function askSend() {
    ask("send", word(data.rater ? "sure_feedback_text" : "sure_send_text"), "yes_send").then(function (yes) {
      if (!yes) return;
      var button = byId("ap-send"), seen = {};
      button.disabled = true;
      button.textContent = word("sending");
      flush().then(function () {
        if (stillOpen().length || refused[END]) { draw(); return null; }
        Object.keys(data.answers).forEach(function (code) { if (data.answers[code].saved) seen[code] = data.answers[code].saved; });
        return post(data.urls.send, {seen: seen});
      }).then(function (result) {
        if (!result) return;
        if (result.ok) finished(result.found.next);
        else if (result.found.answers) newest(result.found);
        else { draw(); problem(result.found.text || word("error_any")); }
      }).catch(function () { button.disabled = false; button.textContent = word("send"); problem(word("not_saved")); });
    });
  }

  function finished(next) {
    leaving = true;
    try { window.localStorage.removeItem(STORE); } catch (error) { /* nothing was kept */ }
    byId("ap-bar").hidden = true;
    if (byId("ap-unknown")) byId("ap-unknown").hidden = true;
    say(null);
    fill(box, [make("h1", {"class": "ap-title", text: word("sent_title")}), make("p", {text: word(data.checker ? "sent_marks_text" : data.rater ? "sent_feedback_text" : "sent_text")})]);
    if (next) box.appendChild(make("a", {"class": "ap-button ap-wide", href: next.url, text: word("next_person", {name: next.name})}));
    box.appendChild(make("a", {"class": "ap-button ap-wide" + (next ? " ap-quiet" : ""), href: data.urls.home, text: word("to_my_tasks")}));
    box.focus();
  }

  // ---------------------------------------------------------------- moving about

  /* A form only to read has no last page for the person: there is nothing to send. */
  function places() { return shown().map(function (question) { return question.code; }).concat(data.readOnly && !data.end ? [] : [END]); }

  function progress() {
    var list = shown().filter(isToMark), filled = list.filter(function (question) { return isFilled(question.code); }).length;
    byId("ap-progress").style.transform = "scaleX(" + (list.length ? filled / list.length : 0) + ")";
  }

  function draw(focus) {
    var list = places();
    if (list.indexOf(here) < 0) here = list[0];
    var total = list.indexOf(END) < 0 ? list.length : list.length - 1;
    var place = list.indexOf(here), locked = here !== END && (data.readOnly || answer(here).locked);
    box.classList.toggle("is-locked", Boolean(locked));
    fill(box, here === END ? endParts() : questionParts(byCode[here], place, total));
    box.querySelectorAll("textarea").forEach(grow);
    endState();
    byId("ap-back").textContent = word("back");
    byId("ap-back").disabled = place === 0;
    byId("ap-next").textContent = word("next");
    byId("ap-next").hidden = place === list.length - 1;
    byId("ap-next").disabled = false;
    byId("ap-all").textContent = here === END ? word("all_questions") : (place + 1) + " / " + total;
    byId("ap-all").setAttribute("aria-label", word("all_questions"));
    drawLanguages();
    byId("ap-close").textContent = word("close");
    document.documentElement.lang = language;
    if (byId("ap-name")) byId("ap-name").textContent = word("my_form");
    if (byId("ap-unknown")) byId("ap-unknown").textContent = word("unknown_person");
    progress();
    var wanted = focus && box.querySelector(focus);
    if (wanted) wanted.focus({preventScroll: true});
  }

  /* The other languages of this form. What is written stays: it is kept by question, not by what the screen shows. */
  function drawLanguages() {
    fill(byId("ap-languages"), data.languages.filter(function (one) { return one[0] !== language; }).map(function (one) {
      return make("button", {type: "button", "class": "ap-top-link", lang: one[0], text: one[1], on: {click: function () { speak(one[0]); }}});
    }));
  }

  function speak(wanted) {
    language = wanted;
    draw();
    byId("ap-languages").firstChild.focus({preventScroll: true});
    if (lastSaid) say(lastSaid[0], lastSaid[1]);
    var form = new FormData();
    form.append("language", language);
    fetch(data.urls.language, {method: "POST", credentials: "same-origin", body: form}).catch(function () {});
  }

  function go(code, direction, isBack) {
    here = code;
    movedAt = Date.now();
    draw();
    box.classList.remove("from-left", "from-right");
    void box.offsetWidth;
    if (direction) box.classList.add(direction > 0 ? "from-right" : "from-left");
    window.scrollTo(0, 0);
    (box.querySelector("h1") || box).focus({preventScroll: true});
    try { if (!isBack) window.history.pushState({at: code}, ""); } catch (error) { /* only the phone's Back button is lost */ }
  }

  function move(by) {
    var list = places(), place = list.indexOf(here) + by;
    if (place >= 0 && place < list.length) go(list[place], by);
  }

  /* Next and Back. With "every answer locks", leaving a new answer asks first and locks it. */
  function step(by) {
    var code = here;
    if (tooSoon()) return;
    if (drafts[code]) { problem(drafts[code].why); var wrong = box.querySelector("input, textarea"); if (wrong) wrong.focus(); return; }
    if (data.checker && by > 0 && code !== END && reasonFor(byCode[code]) && isFilled(code) && byId("ap-why")) {
      byId("ap-why").scrollIntoView({block: "center"}); problem(reasonFor(byCode[code])); return;
    }
    if (!data.lockEach || code === END || data.readOnly || !isFilled(code) || answer(code).locked) { move(by); return; }
    ask("lock", word("sure_lock_text"), "yes_lock").then(function (yes) {
      if (!yes) return;
      var row = answer(code);
      byId("ap-next").disabled = true;
      say("saving");
      flush().then(function () { return refused[code] ? null : post(data.urls.save, {code: code, value: row.value, na: row.na, note: row.note, agreed: row.agreed, lock: true, base: answer(code).saved || ""}); })
        .then(function (result) {
          byId("ap-next").disabled = false;
          if (!result) return;
          if (!result.ok) { say(null); problem(result.found.text || word("error_any")); return; }
          say("saved");
          data.answers[code] = result.found.answer;
          movedAt = 0;
          move(by);
        }).catch(function () { byId("ap-next").disabled = false; problem(word("not_saved")); });
    });
  }

  function closeGrid() { if (grid.close) grid.close(); else grid.removeAttribute("open"); }

  function openGrid() {
    var part = null, body = byId("ap-grid-body");
    byId("ap-grid-title").textContent = word("all_questions");
    byId("ap-grid-close").textContent = word("close");
    fill(body, []);
    shown().forEach(function (question, place) {
      if (question.part !== part) { part = question.part; body.appendChild(make("h3", {text: said(question, "part")})); }
      var done = isFilled(question.code);
      body.appendChild(make("button", {type: "button", "class": done ? "is-done" : "", "aria-current": question.code === here ? "true" : false, on: {click: function () { closeGrid(); go(question.code, 0); }}}, [
        make("b", {text: place + 1}), make("span", {text: said(question, "title")}),
        make("small", {text: !isToMark(question) ? "" : answer(question.code).locked ? word("locked") : done && reasonFor(question) ? word("reason_missing") : word(done ? "answered" : question.required || data.checker ? "open_one" : "optional")})]));
    });
    if (places().indexOf(END) >= 0) body.appendChild(make("button", {type: "button", "aria-current": here === END ? "true" : false, on: {click: function () { closeGrid(); go(END, 0); }}}, [make("b"), make("span", {text: word("last_page")})]));
    if (grid.showModal) grid.showModal(); else grid.setAttribute("open", "");
    var current = body.querySelector("[aria-current]");
    if (current) { current.scrollIntoView({block: "center"}); current.focus({preventScroll: true}); }
  }

  // ---------------------------------------------------------------- start

  byId("ap-back").addEventListener("click", function () { step(-1); });
  byId("ap-next").addEventListener("click", function () { step(1); });
  byId("ap-all").addEventListener("click", openGrid);
  byId("ap-grid-close").addEventListener("click", function () { closeGrid(); });
  window.addEventListener("popstate", function (event) {
    var at = event.state && event.state.at;
    if (leaving) { window.location.href = data.urls.home; return; }
    if (!at) return;
    if (drafts[here]) { window.history.pushState({at: here}, ""); problem(drafts[here].why); return; }
    go(places().indexOf(at) >= 0 ? at : places()[0], -1, true);
  });
  window.addEventListener("online", function () { flush().catch(function () {}); });
  window.addEventListener("beforeunload", function (event) { unloading = true; if (Object.keys(waiting).length && !leaving) { flush().catch(function () {}); event.preventDefault(); event.returnValue = ""; } });

  (function pickUpKept() {
    if (data.readOnly) { try { window.localStorage.removeItem(STORE); } catch (error) { /* nothing was kept */ } return; }
    var kept = {};
    try { kept = JSON.parse(window.localStorage.getItem(STORE) || "{}"); } catch (error) { kept = {}; }
    Object.keys(kept).forEach(function (code) {
      var base = kept[code].base;
      if (base !== undefined && base !== (code === END ? endBase : answer(code).saved || "")) return;
      if (code === END && data.end) { waiting[END] = kept[END]; data.end = endOf(kept[END]); }
      else if (byCode[code] && !answer(code).locked) { waiting[code] = kept[code]; data.answers[code] = {value: kept[code].value, na: kept[code].na, note: kept[code].note, agreed: kept[code].agreed, locked: false, saved: kept[code].base}; }
    });
    keepOnPhone();
    if (Object.keys(waiting).length) flush().catch(function () {});
  }());

  var first = window.history.state && window.history.state.at;
  var todo = shown().filter(function (question) { return isToMark(question) && !isFilled(question.code); })[0];
  here = first && places().indexOf(first) >= 0 ? first : data.readOnly ? places()[0] : data.checker && data.end.usesOverall ? END : todo ? todo.code : END;
  try { window.history.replaceState({at: here}, ""); } catch (error) { /* only the place after a reload is lost */ }
  draw();
}());
