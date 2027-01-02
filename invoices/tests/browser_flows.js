/* Browser flows for the invoices screens (test_browser.py). Usage: node browser_flows.js <flow> '<json config>'; prints "RESULT <json>". */
const { chromium } = require("playwright");

const flow = process.argv[2];
const cfg = JSON.parse(process.argv[3]);
const out = { flow, console: [], pageErrors: [], failed: [], shots: [] };
let clicks = 0, keys = 0;

const DONE = /^(?!Entering|Saving)\S/;
const squash = (text) => String(text || "").replace(/\s+/g, " ").trim();
const money = (text) => Number(String(text).replace(/[^0-9.\-]/g, ""));

async function shot(page, name, full) {
  const file = cfg.shots + "/" + flow + "-" + name + ".png";
  await page.screenshot({ path: file, fullPage: full !== false });
  out.shots.push(flow + "-" + name + ".png");
}
async function click(page, target) { clicks += 1; await (typeof target === "string" ? page.click(target) : target.click()); }
async function typeIn(page, selector, text) {
  const focused = await page.evaluate((s) => document.activeElement === document.querySelector(s), selector);
  if (!focused) { await click(page, selector); }
  await page.keyboard.type(text);
  keys += text.length;
}
async function message(page) { return squash(await page.textContent("#inv-message")); }
async function waitMessage(page, pattern, timeout) {
  await page.waitForFunction((source) => new RegExp(source).test(document.getElementById("inv-message").textContent),
    pattern.source, { timeout: timeout || 10000 });
  return message(page);
}
async function clearMessage(page) { await page.evaluate(() => { document.getElementById("inv-message").textContent = ""; }); }
async function modalOpen(page) {
  await page.waitForFunction(() => !document.getElementById("inv-modal").hidden, null, { timeout: 10000 });
  await page.waitForTimeout(250);
  return page.isVisible("#inv-modal .inv-modal-box");
}
async function modalText(page) { return squash(await page.textContent("#inv-modal-body")); }
async function waitLines(page) { await page.waitForSelector("#inv-lines table.ws-table", { timeout: 15000 }); await page.waitForTimeout(300); }
async function waitChips(page) {
  await page.waitForFunction(() => !document.querySelector("#inv-chips .inv-skeleton") &&
    !!document.querySelector("#inv-chips .ws-group, #inv-chips .inv-message"), null, { timeout: 15000 });
}
async function lines(page) {
  return page.$$eval("#inv-lines table.ws-table tbody.ws-line", (bodies) => bodies.map((body) => {
    const row = body.rows[0];
    return { material: body.dataset.material, challan: row.children[0].querySelector("strong").textContent, toggle: row.children[1].querySelector(".ws-link").textContent.trim(),
      numbers: Array.from(row.children[1].querySelectorAll(".ws-houses-list")).map((item) => item.textContent.trim()).join(" | "),
      houses: [...body.querySelectorAll(".inv-house")].map((b) => b.textContent), qty: row.children[2].textContent.trim(),
      rate: row.children[3].textContent.trim(), gst: row.children[4].textContent.trim(), amount: row.children[5].textContent.trim(),
      inputs: body.querySelectorAll("input").length, detailHidden: body.querySelector(".ws-houses-row").hidden };
  }));
}
async function chips(page) {
  return page.$$eval("#inv-chips .ws-challan", (nodes) => nodes.map((row) => ({
    text: row.textContent.replace(/\s+/g, " ").trim(), onBill: !!row.closest(".ws-group--bill"),
    waiting: row.classList.contains("ws-challan--wait"), ready: !row.closest(".ws-group--bill") && !row.classList.contains("ws-challan--wait") })));
}
async function onBill(page, number) { return (await chips(page)).some((row) => row.onBill && row.text.includes("Challan " + number)); }
async function crumb(page) { return squash(await page.textContent(".page-head .breadcrumbs")).replace(/\s*›\s*/g, " › "); }
async function todo(page) {
  return page.$$eval("#inv-todo li", (n) => n.map((li) => [li.classList.contains("is-done") ? "done" : "todo",
    li.querySelector("span:last-child").textContent.replace(/\s+/g, " ").trim()]));
}
async function system(page) {
  await page.waitForFunction(() => document.getElementById("inv-system").textContent !== "₹0.00", null, { timeout: 10000 });
  return (await page.textContent("#inv-system")).trim();
}
async function addReady(page) {
  /* What the accountant does on a new bill: Add each ready challan (nothing is added by itself). */
  for (let round = 0; round < 30; round += 1) {
    const before = await page.$$eval("#inv-chips .ws-group--bill .ws-challan", (n) => n.length);
    const add = await page.$("#inv-chips .ws-challan .ws-btn--primary:has-text('Add')");
    if (!add) { return; }
    await add.click().catch(() => null);
    await page.waitForFunction((count) => document.querySelectorAll("#inv-chips .ws-group--bill .ws-challan").length > count,
      before, { timeout: 5000 }).catch(() => null);
  }
}
async function worksheet(page, vendor) {
  await page.goto(cfg.base + "/invoices/new/" + (vendor || cfg.vendor) + "/");
  await waitChips(page);
  await addReady(page);
}
async function enter(page, offBy) {
  await worksheet(page);
  await waitLines(page);
  await page.fill("#inv-number", cfg.bill || "SK/412");
  const total = money(await system(page)) + (offBy || 0);
  await page.fill("#inv-total", total.toFixed(2));
  await page.waitForTimeout(600);
  await page.keyboard.press("Control+s");
  const said = await waitMessage(page, DONE);
  out.enteredPopup = await closeEntered(page);
  return said;
}
async function closeEntered(page) {
  /* After a bill is entered a popup offers Back or Stay; the flows stay on the bill. */
  const shown = await page.waitForFunction(() => !document.getElementById("inv-modal").hidden &&
    /Bill entered/.test(document.getElementById("inv-modal-title").textContent), null, { timeout: 3000 }).then(() => true, () => false);
  if (!shown) { return null; }
  const popup = { title: squash(await page.textContent("#inv-modal-title")), text: squash(await page.textContent("#inv-modal-body")),
    back: squash(await page.textContent("#inv-modal-ok")), stay: squash(await page.textContent("#inv-modal .inv-modal-actions [data-close]")) };
  await page.click("#inv-modal .inv-modal-actions [data-close]");
  await page.waitForTimeout(150);
  return popup;
}
async function colours(page, selector) {
  return page.$eval(selector, (node) => { const style = getComputedStyle(node);
    return { text: node.textContent.trim(), color: style.color, background: style.backgroundColor }; });
}
async function width(page) {
  return page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
}
async function headButtons(page) {
  return page.$$eval(".ws-head-actions button", (n) => n.filter((b) => !b.hidden).map((b) => b.textContent.trim()));
}
async function openMaterials(page) {
  for (const arrow of await page.$$("#inv-lines tbody.ws-mat:not(.is-open) .ws-expand")) { await arrow.click(); }
}
async function materials(page) {
  return page.$$eval("#inv-lines tbody.ws-mat", (bodies) => bodies.map((body) => {
    const row = body.rows[0];
    return { name: row.querySelector("strong").textContent, open: body.classList.contains("is-open"),
      challans: row.children[0].querySelector("small").textContent, houses: row.children[1].textContent.trim(),
      qty: row.children[2].textContent.trim(), rate: row.children[3].textContent.trim(), amount: row.children[5].textContent.trim(),
      shown: [...body.parentNode.querySelectorAll("tbody.ws-line")].filter((line) => line.dataset.material === row.querySelector("strong").textContent && !line.hidden).length };
  }));
}
async function openHouses(page, index) {
  await openMaterials(page);
  const toggles = await page.$$("#inv-lines table.ws-table tbody.ws-line tr:first-child .ws-link");
  await toggles[index || 0].click();
  await page.waitForTimeout(150);
}
async function verifyDialog(page) {
  await page.waitForFunction(() => { const box = document.querySelector("#inv-modal-body .inv-blockers");
    return box && /is-(blocked|clear)/.test(box.className); }, null, { timeout: 10000 }).catch(() => null);
  await page.waitForTimeout(400);
}

const flows = {
  /* Design review: the bill page in its states, screenshots only. */
  async look(page) {
    await worksheet(page);
    await page.waitForTimeout(800);
    await shot(page, "start", false);
    await page.fill("#inv-number", "SK/412");
    await page.fill("#inv-total", "100");
    await page.waitForTimeout(1500);
    await shot(page, "typed", false);
    await page.evaluate(() => window.scrollTo(0, 600));
    await page.waitForTimeout(300);
    await shot(page, "typed-lower", false);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.click("#inv-enter");
    await page.waitForTimeout(1500);
    await shot(page, "error", false);
    out.modal = squash(await page.textContent("#inv-modal-body"));
  },

  /* 1. Overview → + New invoice → vendor card → bill page (challan already on the bill) → Ctrl+S */
  /* A long bill: every ready challan added, one closed row per material, totals as the server's. */
  async longbill(page) {
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto(cfg.base + "/invoices/new/" + cfg.vendor + "/");
    await waitChips(page);
    await addReady(page);
    await waitLines(page);
    out.materials = await materials(page);
    out.lineCount = (await lines(page)).length;
    out.itemsHeight = await page.$eval("#inv-lines", (box) => Math.round(box.getBoundingClientRect().height));
    out.system = squash(await page.textContent("#inv-system"));
    out.amounts = out.materials.map((row) => row.amount);
    out.width = await width(page);
    await shot(page, "closed");
    await openMaterials(page);
    out.openHeight = await page.$eval("#inv-lines", (box) => Math.round(box.getBoundingClientRect().height));
    out.shownOpen = (await materials(page)).map((row) => row.shown);
    out.widthOpen = await width(page);
    await shot(page, "open");
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await page.waitForTimeout(200);
    out.sourceBox = await page.$eval(".ws-source", (box) => { const r = box.getBoundingClientRect(); return { top: Math.round(r.top), bottom: Math.round(r.bottom) }; });
    await shot(page, "bottom", false);
  },

  /* One sponsor per bill: the first challan sets it; other sponsors' challans wait aside until all are removed. */
  async sponsors(page) {
    await page.goto(cfg.base + "/invoices/new/" + cfg.vendor + "/");
    await waitChips(page);
    const panel = async () => ({
      ready: await page.$$eval("#inv-chips .ws-group--ready .ws-challan", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim())),
      other: await page.$$eval("#inv-chips .ws-group--other .ws-challan", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim())),
      header: await page.$eval("#inv-sponsor", (n) => (n.hidden ? "" : n.textContent.trim())) });
    out.before = await panel();
    await click(page, "#inv-chips .ws-group--ready .ws-challan:has-text('" + cfg.first + "') button:has-text('Add')");
    await waitLines(page);
    out.after = await panel();
    out.lines = await lines(page);
    await shot(page, "one-sponsor");
    await click(page, "#inv-chips .ws-group--bill .ws-challan button:has-text('Remove')");
    await page.waitForTimeout(600);
    out.removed = await panel();
  },

  async normal(page) {
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    await shot(page, "overview");
    out.colours = { newInvoice: await colours(page, "header.inv-top a.inv-btn--primary") };
    await click(page, "header.inv-top a:has-text('+ New invoice')");
    await page.waitForSelector(".inv-cards");
    out.desk = { url: page.url(), heading: squash(await page.textContent(".inv-ask h2")),
      cities: await page.$$eval(".inv-city-list a", (n) => n.map((a) => a.textContent.trim())),
      cards: await page.$$eval(".inv-vendor", (n) => n.map((c) => c.textContent.replace(/\s+/g, " ").trim())) };
    await shot(page, "desk");
    out.colours.cardButton = await colours(page, ".inv-cards a[href$='/invoices/new/" + cfg.vendor + "/']");
    await click(page, ".inv-cards a[href$='/invoices/new/" + cfg.vendor + "/']");
    await waitChips(page);
    out.focusAtStart = await page.evaluate(() => document.activeElement && document.activeElement.id);
    out.chipsBeforeAdd = await chips(page);
    out.todoBeforeAdd = await todo(page);
    await addReady(page);
    await waitLines(page);
    out.breadcrumb = await crumb(page);
    out.chipsAtStart = await chips(page);
    out.lines = await lines(page);
    out.materials = await materials(page);
    await openMaterials(page);
    out.materialsOpen = await materials(page);
    out.todoAtStart = await todo(page);
    out.remarksAtStart = await page.$$eval("#inv-remarks .inv-remark", (n) => n.map((r) => [r.className, r.textContent.trim()]));
    out.dateDefault = await page.inputValue("#inv-date");
    await shot(page, "worksheet");
    await typeIn(page, "#inv-number", "SK/412");
    out.systemTotal = await system(page);
    out.subtotal = (await page.textContent("#inv-subtotal")).trim();
    const typed = money(out.systemTotal).toFixed(2);
    await typeIn(page, "#inv-total", typed);
    await page.waitForTimeout(800);
    out.diff = { text: squash(await page.textContent("#inv-round")), className: await page.getAttribute("#ws-diff", "class") };
    out.todoBeforeEnter = await todo(page);
    keys += 1;
    await page.keyboard.press("Control+s");
    out.message = await waitMessage(page, /Bill entered|refused|cannot|not|differs/i);
    out.enteredPopup = await closeEntered(page);
    await page.waitForTimeout(1200);
    out.url = page.url();
    out.chipsAfter = await chips(page);
    out.saved = squash(await page.textContent("#inv-saved"));
    out.buttons = await headButtons(page);
    out.clicks = clicks; out.keys = keys;
    await shot(page, "entered");
    await page.reload();
    await waitLines(page);
    out.reopened = { number: await page.inputValue("#inv-number"), total: await page.inputValue("#inv-total"),
      chips: await chips(page), enterText: (await page.textContent("#inv-enter")).trim(),
      breadcrumb: await crumb(page) };
    await shot(page, "reopened");
  },

  /* 1b. Remove the challan from the bill, add it back; open the houses of a line */
  async removeadd(page) {
    await worksheet(page);
    await waitLines(page);
    out.start = await chips(page);
    out.linesAtStart = (await lines(page)).length;
    await click(page, "#inv-chips .ws-group--bill button:has-text('Remove')");
    await page.waitForTimeout(1200);
    out.afterRemove = await chips(page);
    out.itemsAfterRemove = squash(await page.textContent("#inv-lines"));
    await shot(page, "removed");
    await click(page, "#inv-chips .ws-challan button:has-text('Add')");
    await waitLines(page);
    out.afterAdd = await chips(page);
    out.linesAfterAdd = await lines(page);
    await openHouses(page, 0);
    out.toggled = await page.$eval("#inv-lines table.ws-table tbody .ws-houses-row", (row) => ({ hidden: row.hidden,
      houses: [...row.querySelectorAll(".inv-house")].map((b) => b.textContent), visible: row.getBoundingClientRect().height > 0 }));
    out.expanded = await page.getAttribute("#inv-lines table.ws-table tbody.ws-line tr:first-child .ws-link", "aria-expanded");
    await shot(page, "houses", false);
  },

  /* 2. Total ₹5 off: reason box, checklist counts it, Enter refused (pop-up) then entered with a reason */
  async off5(page) {
    await worksheet(page);
    await waitLines(page);
    await page.fill("#inv-number", "SK/413");
    out.systemTotal = await system(page);
    await page.fill("#inv-total", (money(out.systemTotal) + 5).toFixed(2));
    await page.waitForSelector("#inv-remarks .inv-remark.is-reason input", { timeout: 8000 }).catch(() => null);
    await page.waitForTimeout(400);
    out.remarks = squash(await page.textContent("#inv-remarks"));
    out.reasonBox = await page.isVisible("#inv-remarks .inv-remark.is-reason input");
    out.diff = { text: squash(await page.textContent("#inv-round")), className: await page.getAttribute("#ws-diff", "class") };
    out.todoWithReason = await todo(page);
    await page.keyboard.press("Control+s");
    out.refused = await waitMessage(page, /\S/);
    out.popupVisible = await modalOpen(page);
    out.popupTitle = squash(await page.textContent("#inv-modal-title"));
    out.popup = await modalText(page);
    out.refusedMessage = await message(page);
    out.urlAfterRefused = page.url();
    await shot(page, "refused", false);
    await page.keyboard.press("Escape");
    if (out.reasonBox) {
      await page.fill("#inv-remarks .inv-remark.is-reason input", "Vendor added a delivery charge");
      await page.waitForTimeout(200);
      out.todoAfterReason = await todo(page);
      await clearMessage(page);
      await page.keyboard.press("Control+s");
      out.entered = await waitMessage(page, DONE);
      out.enteredPopup = await closeEntered(page);
      await page.waitForTimeout(800);
      out.url = page.url();
      await shot(page, "entered");
    }
  },

  /* 2b. Enter without a bill number: pop-up lists it; Show me focuses the box, which shows its error under it */
  async showme(page) {
    await worksheet(page);
    await waitLines(page);
    await page.fill("#inv-total", money(await system(page)).toFixed(2));
    await page.waitForTimeout(800);
    await page.click("#inv-enter");
    out.popupVisible = await modalOpen(page);
    out.popupTitle = squash(await page.textContent("#inv-modal-title"));
    out.popup = await modalText(page);
    out.problemField = await page.$eval("#inv-number", (input) => input.closest(".ws-field").className);
    out.fieldError = squash(await page.textContent("#inv-number + .ws-error, .ws-field:has(#inv-number) .ws-error").catch(() => ""));
    await shot(page, "popup", false);
    await page.click("#inv-modal-body .inv-problems button:has-text('Show me')");
    await page.waitForTimeout(700);
    out.popupClosed = await page.$eval("#inv-modal", (m) => m.hidden);
    out.focus = await page.evaluate(() => document.activeElement && document.activeElement.id);
    await shot(page, "focused", false);
    await page.fill("#inv-number", "SK/700");
    await page.waitForTimeout(300);
    out.afterTyping = await page.$eval("#inv-number", (input) => ({ cls: input.closest(".ws-field").className,
      errors: input.closest(".ws-field").querySelectorAll(".ws-error").length }));
  },

  /* 3a. Waiting challan with photos: Check now dialog, Verify only after every photo is opened, then on the bill */
  async checknow(page) {
    await page.goto(cfg.base + "/invoices/new/?city=" + cfg.city);
    out.navkarCard = squash(await page.$eval(".inv-cards a[href$='/invoices/new/" + cfg.navkar + "/']", (a) => a.closest(".inv-vendor").textContent));
    await click(page, ".inv-cards a[href$='/invoices/new/" + cfg.navkar + "/']");
    await waitChips(page);
    out.chipsBefore = await chips(page);
    await shot(page, "waiting");
    const check = await page.$("#inv-chips .ws-challan--wait button:has-text('Check now')");
    out.checkButton = !!check;
    if (!check) { return; }
    await check.click();
    out.dialogVisible = await modalOpen(page);
    await verifyDialog(page);
    await page.waitForSelector("#inv-modal-body .inv-thumb img", { timeout: 8000 }).catch(() => null);
    await page.waitForTimeout(500);
    out.dialogTitle = squash(await page.textContent("#inv-modal-title"));
    out.dialog = await modalText(page);
    out.blockers = { className: await page.getAttribute("#inv-modal-body .inv-blockers", "class"),
      text: squash(await page.textContent("#inv-modal-body .inv-blockers")) };
    out.photos = await page.$$eval("#inv-modal-body .inv-thumb", (n) => n.length);
    const verify = "#inv-modal-body button:has-text('Verify')";
    out.verifyDisabledAtStart = await page.$eval(verify, (b) => b.disabled);
    await shot(page, "dialog", false);
    const thumbs = await page.$$("#inv-modal-body .inv-thumb");
    out.verifyDisabledAfterEach = [];
    for (const thumb of thumbs) {
      await thumb.click();
      await page.waitForTimeout(150);
      out.verifyDisabledAfterEach.push(await page.$eval(verify, (b) => b.disabled));
    }
    for (const tick of await page.$$("#inv-modal-body input[type=checkbox]")) { await tick.check(); }
    await shot(page, "photos-opened", false);
    if (await page.$eval(verify, (b) => b.disabled)) { return; }
    await page.click(verify);
    out.message = await waitMessage(page, /\S/);
    await page.waitForTimeout(1800);
    out.dialogClosed = await page.$eval("#inv-modal", (m) => m.hidden);
    out.chipsAfter = await chips(page);
    out.linesAfter = squash(await page.textContent("#inv-lines"));
    await shot(page, "verified");
  },

  /* 3b. Waiting challan: without a photo Check now says so; Ask data team with a note; Add a note */
  async waiting(page) {
    await worksheet(page, cfg.navkar);
    out.chipsBefore = await chips(page);
    const check = await page.$("#inv-chips .ws-challan--wait button:has-text('Check now')");
    out.checkButton = !!check;
    if (check) {
      await check.click();
      out.dialogVisible = await modalOpen(page);
      await verifyDialog(page);
      out.dialog = await modalText(page);
      out.verifyDisabled = await page.$eval("#inv-modal-body button:has-text('Verify')", (b) => b.disabled).catch(() => null);
      await shot(page, "no-photo", false);
      await page.keyboard.press("Escape");
      out.closedByEscape = await page.$eval("#inv-modal", (m) => m.hidden);
    }
    const ask = await page.$("#inv-chips .ws-challan--wait button:has-text('Ask data team')");
    out.askButton = !!ask;
    if (ask) {
      await ask.click();
      out.askButtonText = squash(await ask.textContent());
      out.askDialog = await modalOpen(page) && await modalText(page);
      out.askRows = await page.$$eval("#inv-modal-body .inv-tick", (n) => n.map((row) => [row.textContent, row.querySelector("input").checked]));
      await page.fill("#inv-modal-body textarea", "The vendor comes on Monday");
      await shot(page, "ask", false);
      await page.click("#inv-modal-ok");
      out.message = await waitMessage(page, /\S/);
      await shot(page, "asked");
      await page.reload();
      await waitChips(page);
      out.afterReload = await page.$$eval("#inv-chips .ws-challan--wait", (n) => n.map((row) => row.textContent.replace(/\s+/g, " ").trim()));
    }
    const note = await page.$("#inv-chips .ws-challan--wait button:has-text('Add a note')");
    out.noteButton = !!note;
    if (note) {
      await clearMessage(page);
      await note.click();
      await modalOpen(page);
      await page.fill("#inv-modal-body textarea", "Please check before Friday");
      await page.click("#inv-modal-ok");
      out.noteMessage = await waitMessage(page, /\S/);
    }
  },

  /* 4. House button → change-request dialog; Send → ⚑ */
  async request(page) {
    out.entered = await enter(page, 0);
    await page.waitForTimeout(800);
    await openHouses(page, 0);
    const house = page.locator("#inv-lines button.inv-house", { hasText: "415 (230)" }).first();
    out.houseTitle = await house.getAttribute("title");
    await house.click();
    out.dialogVisible = await modalOpen(page);
    out.dialogTitle = squash(await page.textContent("#inv-modal-title"));
    out.dialog = await modalText(page);
    await page.selectOption("#inv-modal-body select", "quantity");
    await page.fill("#inv-modal-body input", "200");
    await page.fill("#inv-modal-body textarea", "Challan says 200 bricks");
    await shot(page, "dialog", false);
    await clearMessage(page);
    await page.click("#inv-modal-ok");
    out.sent = await waitMessage(page, /\S/);
    await page.waitForFunction(() => /⚑/.test(document.getElementById("inv-lines").textContent), null, { timeout: 8000 }).catch(() => null);
    out.houseAfter = await house.textContent();
    out.toggleAfter = squash(await page.textContent("#inv-lines table.ws-table tbody.ws-line tr:first-child .ws-link"));
    out.remarksAfter = squash(await page.textContent("#inv-remarks"));
    await shot(page, "flagged", false);
    out.head = await page.evaluate(() => {
      const tops = [...document.querySelectorAll(".ws-head-actions button")].filter((b) => !b.hidden)
        .map((b) => [Math.round(b.getBoundingClientRect().top), Math.round(b.getBoundingClientRect().right)]);
      return { rows: new Set(tops.map((t) => t[0])).size, right: Math.max.apply(null, tops.map((t) => t[1])) };
    });
  },

  /* 5. A bill paid in the old way (no Mark paid button now) opens locked; reload stays locked; History lists events */
  async paid(page) {
    await page.goto(cfg.base + "/invoices/" + cfg.bill_id + "/");
    await waitLines(page);
    await page.waitForTimeout(800);
    const state = async () => ({
      locked: await page.isVisible("#inv-locked"), lockedText: squash(await page.textContent("#inv-locked")),
      disabled: await page.$$eval("#inv-number, #inv-date, #inv-total, #inv-transport, #inv-loading, #inv-chips .ws-challan button, #inv-lines button.inv-house, #inv-remarks input",
        (n) => n.map((x) => (x.id || x.className) + ":" + x.disabled)),
      buttons: await headButtons(page),
      todoHidden: await page.$eval("#inv-todo", (n) => n.hidden) });
    out.after = await state();
    await shot(page, "locked");
    await page.reload();
    await waitLines(page);
    await page.waitForTimeout(500);
    out.afterReload = await state();
    await page.keyboard.press("Control+s");
    await page.waitForTimeout(800);
    out.ctrlSOnPaid = await message(page);
    await page.click("#inv-history");
    out.historyVisible = await modalOpen(page);
    out.history = await page.$$eval("#inv-modal-body .inv-remark strong", (n) => n.map((x) => x.textContent));
    out.historyText = await modalText(page);
    out.browserNow = await page.evaluate(() => { const d = new Date(); return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2); });
    await shot(page, "history", false);
  },

  /* A waiting challan says "Save that bill again": open that bill, see what changed, Save changes; then the challan is ready. */
  async saveAgain(page) {
    const list = async () => {
      await page.goto(cfg.base + "/invoices/new/" + cfg.vendor + "/");
      await waitChips(page);
      return (await chips(page)).filter((row) => row.text.includes("203"));
    };
    out.before = await list();
    await page.goto(cfg.base + "/invoices/" + cfg.bill_id + "/");
    await waitLines(page);
    await page.waitForTimeout(800);
    out.remarks = squash(await page.textContent("#inv-remarks"));
    out.reopened = (await lines(page)).map((row) => [row.material, row.challan, row.houses]);
    out.savedLabel = squash(await page.textContent("#inv-saved"));
    await shot(page, "changed");
    out.button = squash(await page.textContent("#inv-enter"));
    await page.click("#inv-enter");
    out.message = await waitMessage(page, /\S/);
    await closeEntered(page);
    out.after = await list();
  },

  /* 5c. Is it one delivery or two (A37): answered with the select on the bill, kept, changed later on the saved bill */
  async answerPair(page) {
    const list = async () => {
      await page.goto(cfg.base + "/invoices/new/" + cfg.vendor + "/");
      await waitChips(page);
      return chips(page);
    };
    const houses = async () => (await lines(page)).map((row) => row.houses.join(" "));
    const pick = async (answer) => {
      await Promise.all([page.waitForResponse((r) => r.url().includes("preview")), page.selectOption("#inv-remarks select[data-reason]", { label: answer })]);
      await page.waitForTimeout(500);
      return houses();
    };
    out.before = await list();
    await page.click("#inv-chips .ws-challan:has-text('" + cfg.slum + "'):has-text('Challan 123') .ws-btn--primary");
    await waitLines(page);
    await page.waitForTimeout(600);
    out.remarks = squash(await page.textContent("#inv-remarks"));
    out.choices = await page.$$eval("#inv-remarks select[data-reason] option", (n) => n.map((o) => o.textContent));
    out.unanswered = await houses();
    await shot(page, "question");
    out.two = await pick("Two deliveries");
    out.same = await pick("The same material");
    await page.fill("#inv-number", "SK/900");
    await page.fill("#inv-total", money(await system(page)).toFixed(2));
    await page.waitForTimeout(600);
    await page.keyboard.press("Control+s");
    out.message = await waitMessage(page, DONE);
    await closeEntered(page);
    const saved = page.url();
    out.afterSame = await list();
    await page.goto(saved);
    await waitLines(page);
    await page.waitForTimeout(800);
    out.kept = await page.$eval("#inv-remarks select[data-reason]", (n) => n.value);
    out.reopened = await pick("Two deliveries");
    await clearMessage(page);
    await page.click("#inv-enter");
    out.again = await waitMessage(page, /\S/);
    await closeEntered(page);
    out.afterTwo = await list();
    await shot(page, "after");
  },

  /* 6. Cancel needs ≥10 characters (error inside the dialog), then cancels */
  async cancel(page) {
    out.entered = await enter(page, 0);
    await page.waitForTimeout(800);
    await page.click("#inv-cancel");
    out.dialogVisible = await modalOpen(page);
    await page.fill("#inv-modal-body textarea", "short");
    await page.click("#inv-modal-ok");
    await page.waitForSelector("#inv-modal-body .inv-modal-error", { timeout: 5000 }).catch(() => null);
    out.shortError = squash(await page.textContent("#inv-modal-body")).replace(/^Reason, kept in the history ?/, "");
    out.stillOpen = !(await page.$eval("#inv-modal", (m) => m.hidden));
    await shot(page, "short", false);
    await page.fill("#inv-modal-body textarea", "Vendor sent this bill twice by mistake");
    await clearMessage(page);
    await page.click("#inv-modal-ok");
    out.message = await waitMessage(page, /\S/);
    await page.waitForTimeout(600);
    out.locked = squash(await page.textContent("#inv-locked"));
    out.saved = squash(await page.textContent("#inv-saved"));
    out.disabledNumber = await page.$eval("#inv-number", (x) => x.disabled);
    await shot(page, "cancelled");
  },

  /* 7. Draft autosave; leaving asks; Throw away draft returns to the desk */
  async autosave(page) {
    await worksheet(page);
    await waitLines(page);
    await page.fill("#inv-number", "SK/500");
    out.afterTyping = squash(await page.textContent("#inv-saved"));
    const t0 = Date.now();
    await page.waitForFunction(() => /Draft saved/.test(document.getElementById("inv-saved").textContent), null, { timeout: 12000 }).catch(() => null);
    out.savedAfterMs = Date.now() - t0;
    out.firstSave = squash(await page.textContent("#inv-saved"));
    out.urlAfterSave = page.url();
    out.buttons = await headButtons(page);
    await shot(page, "draft");
    await page.fill("#inv-transport", "150");
    out.afterTransport = squash(await page.textContent("#inv-saved"));
    let dialog = null;
    page.once("dialog", async (d) => { dialog = d.type(); await d.dismiss(); });
    await page.click(".ws-back").catch(() => {});
    await page.waitForTimeout(800);
    out.leaveDialog = dialog;
    out.urlAfterLeave = page.url();
    await page.waitForFunction(() => /Draft saved/.test(document.getElementById("inv-saved").textContent), null, { timeout: 12000 }).catch(() => null);
    out.secondSave = squash(await page.textContent("#inv-saved"));
    await page.click("#inv-discard");
    out.discardVisible = await modalOpen(page);
    out.discardText = await modalText(page);
    await shot(page, "discard", false);
    await Promise.all([page.waitForNavigation({ timeout: 10000 }).catch(() => null), page.click("#inv-modal-ok")]);
    await page.waitForTimeout(500);
    out.urlAfterDiscard = page.url();
    out.deskHeading = squash(await page.textContent(".inv-ask h2").catch(() => ""));
    await shot(page, "desk");
  },

  /* 8. Bill date: today by default; 31-02-2026 gives a clear message */
  async date(page) {
    await worksheet(page);
    await waitLines(page);
    out.dateDefault = await page.inputValue("#inv-date");
    out.dateLabel = squash(await page.textContent("label[for=inv-date]"));
    await page.fill("#inv-number", "SK/800");
    await page.fill("#inv-date", "31-02-2026");
    await page.press("#inv-date", "Tab");
    await page.waitForTimeout(300);
    out.blurMessage = await message(page);
    out.todo = await todo(page);
    await shot(page, "wrong");
    await clearMessage(page);
    await page.keyboard.press("Control+s");
    await page.waitForTimeout(800);
    out.saveMessage = await message(page);
    out.savePopup = await page.$eval("#inv-modal", (m) => !m.hidden);
    out.saveField = await page.$eval("#inv-date", (input) => input.closest(".ws-field").className);
    await page.keyboard.press("Escape");
    await page.fill("#inv-date", "2026-12-10");
    await page.press("#inv-date", "Tab");
    await page.waitForTimeout(300);
    out.isoMessage = await message(page);
    await page.fill("#inv-date", "10-12-2026");
    await page.press("#inv-date", "Tab");
    await page.waitForTimeout(300);
    out.goodTitle = await page.getAttribute("#inv-date", "title");
    out.goodMessage = await message(page);
    await page.fill("#inv-date", "");
    await page.waitForTimeout(600);
    await clearMessage(page);
    const before = out.failed.length;
    out.whileTyping = [];
    await page.click("#inv-date");
    for (const key of "09-12-2026") {
      await page.keyboard.type(key);
      await page.waitForTimeout(450);
      const said = await message(page);
      if (said) { out.whileTyping.push(said); }
    }
    out.failedWhileTyping = out.failed.slice(before);
    await shot(page, "typing");
  },

  /* 9. Transport changed quickly; a late answer for an earlier value must not win */
  async race(page) {
    await worksheet(page);
    await waitLines(page);
    await page.fill("#inv-number", "SK/900");
    await system(page);
    await page.waitForTimeout(800);
    let delayed = 0;
    await page.route("**/invoices/api/preview.json", async (route) => {
      const sent = JSON.parse(route.request().postData() || "{}");
      if (sent.transport === "100") { delayed += 1; await new Promise((r) => setTimeout(r, 2500)); }
      await route.continue();
    });
    await page.fill("#inv-transport", "100");
    await page.waitForTimeout(600);
    await page.fill("#inv-transport", "250");
    await page.waitForTimeout(100);
    await page.fill("#inv-transport", "300");
    await page.waitForTimeout(4000);
    out.delayed = delayed;
    out.figures = { subtotal: (await page.textContent("#inv-subtotal")).trim(), gst: (await page.textContent("#inv-gst-total")).trim(),
      charges: (await page.textContent("#inv-charges")).trim(), system: (await page.textContent("#inv-system")).trim(),
      transport: await page.inputValue("#inv-transport") };
    await shot(page, "after");
  },

  /* 10. Names with markup show as text everywhere */
  async escaping(page) {
    await page.addInitScript(() => { window.__xss = 0; });
    const count = () => page.evaluate(() => ({
      b: document.querySelectorAll(".inv-page b").length, img: [...document.querySelectorAll(".inv-page img")].filter((i) => !/data:image/.test(i.src)).length,
      script: [...document.querySelectorAll(".inv-page script")].filter((s) => !s.src && !["inv-data", "mk-data"].includes(s.id)).length, xss: window.__xss }));
    out.pages = {};
    await page.goto(cfg.base + "/invoices/new/?city=" + cfg.city);
    out.pages.desk = Object.assign(await count(), { text: (await page.textContent(".inv-cards")).includes(cfg.markup) });
    await shot(page, "desk");
    await worksheet(page);
    await waitLines(page);
    await page.fill("#inv-number", "SK/<b>7</b>");
    await page.waitForTimeout(1200);
    out.pages.worksheet = Object.assign(await count(), { head: (await page.textContent(".ws-head-title h2")).includes(cfg.markup),
      crumb: (await page.textContent(".page-head .breadcrumbs")).includes(cfg.markup),
      sponsors: squash(await page.textContent("#inv-lines .inv-sponsors")) });
    await shot(page, "worksheet");
    await page.fill("#inv-total", money(await system(page)).toFixed(2));
    await page.waitForTimeout(600);
    await page.keyboard.press("Control+s");
    out.entered = await waitMessage(page, DONE);
    out.enteredPopup = await closeEntered(page);
    await page.waitForTimeout(800);
    await page.goto(cfg.base + "/invoices/bills/?city=" + cfg.city);
    out.pages.bills = Object.assign(await count(), { text: (await page.textContent(".inv-table")).includes(cfg.markup),
      vendorOption: (await page.textContent("select[name=vendor]")).includes(cfg.markup) });
    await shot(page, "bills");
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    out.pages.overview = await count();
    await page.goto(cfg.base + "/invoices/rates/" + cfg.vendor + "/");
    out.pages.rates = Object.assign(await count(), { title: (await page.textContent(".vd-title h2")).includes(cfg.markup) });
    await shot(page, "rates");
    await page.goto(cfg.base + "/invoices/to-bill/?city=" + cfg.city);
    out.pages.toBill = await count();
  },
  /* 11. Every tab with a city: bills filters, houses to bill, downloads, requests, rates, kits */
  async tabs(page) {
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    out.tabs = await page.$$eval(".inv-tabs a", (n) => n.map((a) => [a.textContent.trim(), a.getAttribute("href")]));
    out.overview = { tiles: await page.$$eval(".inv-tile", (n) => n.map((t) => t.textContent.replace(/\s+/g, " ").trim())) };
    await shot(page, "overview");
    await page.click(".inv-tabs a:has-text('All bills')");
    await page.waitForSelector(".inv-filters");
    out.bills = { all: await page.$$eval(".inv-table tbody tr", (n) => n.length) };
    await Promise.all([page.waitForNavigation(), page.selectOption("select[name=status]", "counted")]);
    out.bills.entered = { url: page.url(), rows: await page.$$eval(".inv-table tbody tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim())) };
    await Promise.all([page.waitForNavigation(), page.selectOption("select[name=source]", "trial")]);
    out.bills.trial = await page.$$eval(".inv-table tbody tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    out.bills.statusOptions = await page.$$eval("select[name=status] option", (n) => n.map((o) => o.value));
    await Promise.all([page.waitForNavigation(), page.selectOption("select[name=source]", "")]);
    await Promise.all([page.waitForNavigation(), page.selectOption("select[name=status]", "")]);
    await page.fill("input[name=q]", "412");
    await Promise.all([page.waitForNavigation(), page.click(".inv-filters button")]);
    out.bills.search = await page.$$eval(".inv-table tbody tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    await shot(page, "bills");
    await page.click(".inv-tabs a:has-text('Houses to bill')");
    await page.waitForSelector(".inv-table");
    out.toBill = await page.$$eval(".inv-table tbody tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    await shot(page, "to-bill");
    await page.goto(cfg.base + "/invoices/downloads/?city=" + cfg.city);
    await page.waitForSelector(".inv-downloads");
    await shot(page, "downloads");
    const statuses = {};
    page.on("response", (r) => { if (/\/downloads\/.+\.xlsx/.test(r.url())) { statuses[r.url().replace(cfg.base, "")] = r.status(); } });
    out.downloads = [];
    const links = await page.$$eval("a.inv-download[href*='.xlsx']", (n) => n.map((a) => a.getAttribute("href")));
    for (const href of links) {
      const [download] = await Promise.all([page.waitForEvent("download", { timeout: 15000 }), page.click(".inv-download[href='" + href + "']")]);
      const file = cfg.shots + "/" + download.suggestedFilename();
      await download.saveAs(file);
      out.downloads.push({ href, file, name: download.suggestedFilename() });
    }
    await page.waitForTimeout(300);
    out.downloadStatuses = statuses;
    const toBillLink = await page.goto(cfg.base + "/invoices/to-bill/?city=" + cfg.city).then(() => page.textContent("button[name=format]"));
    out.toBillDownload = toBillLink;
    await page.click(".inv-tabs a:has-text('Requests')");
    await page.waitForSelector(".inv-card");
    out.requestsBefore = squash(await page.textContent(".inv-page"));
    await shot(page, "requests");
    page.on("dialog", async (d) => { (out.confirms = out.confirms || []).push(d.message()); await d.accept(); });
    await page.fill("input[name=reason]", "Found the right count myself");
    await Promise.all([page.waitForNavigation(), page.click("button:has-text('Withdraw')")]);
    out.afterWithdraw = { notes: await page.$$eval(".messagelist li", (n) => n.map((p) => p.textContent.trim())),
      open: squash(await page.textContent(".inv-card h2")) };
    await Promise.all([page.waitForNavigation(), page.click("button:has-text('Accept AVNI as it is')")]);
    out.afterAccept = { notes: await page.$$eval(".messagelist li", (n) => n.map((p) => p.textContent.trim())),
      acceptLeft: await page.$$eval("button", (n) => n.filter((b) => /Accept AVNI/.test(b.textContent)).length) };
    await shot(page, "requests-after");
    await page.click(".inv-tabs a:has-text('Vendors')");
    await page.waitForSelector(".vd-list-head");
    out.vendorsPage = squash(await page.textContent(".vd-list-head h2"));
    await page.click("#inv-vendor-rows a[href$='/vendors/" + cfg.vendor + "/']");
    await page.waitForSelector(".vd-tabs");
    await page.waitForSelector(".rt-item");
    const panel = "#rt-change-" + cfg.cement;
    await page.click("[data-toggle='" + panel + "']");
    out.gstOptions = await page.$$eval(panel + " select[name=gst_percent] option", (n) => n.map((o) => o.value));
    out.gstSelected = await page.inputValue(panel + " select[name=gst_percent]");
    await page.fill(panel + " input[name=rate]", "300");
    out.withGst = squash(await page.textContent(panel + " [data-with-gst]"));
    await page.click(panel + " .rt-price summary");
    await page.fill(panel + " input[name=price_with_gst]", "360");
    await Promise.all([page.waitForNavigation(), page.click(panel + " button:has-text('Save the new rate')")]);
    out.bothWays = await page.$$eval(".messagelist li", (n) => n.map((p) => p.textContent.trim()));
    await shot(page, "rates-both");
    await page.click("[data-toggle='" + panel + "']");
    await page.click(panel + " .rt-price summary");
    await page.fill(panel + " input[name=price_with_gst]", "360");
    await page.selectOption(panel + " select[name=gst_percent]", "18");
    await Promise.all([page.waitForNavigation(), page.click(panel + " button:has-text('Save the new rate')")]);
    out.rateSaved = await page.$$eval(".messagelist li", (n) => n.map((p) => p.textContent.trim()));
    out.rateRows = await page.$$eval(".rt-item .rt-row", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    await shot(page, "rates");
    await page.click(".inv-tabs a:has-text('Materials and kits')");
    await page.click("a:has-text('Kits per city')");
    await page.waitForSelector(".inv-pick");
    await page.click(".inv-pick a[href$='/kits/" + cfg.city + "/']");
    await page.waitForSelector("select[name=kit_type]");
    out.kitBefore = await page.$$eval(".inv-table tbody tr", (n) => n.length);
    await page.selectOption("select[name=kit_type]", "A");
    await page.selectOption("select[name=phase]", "p1");
    await page.selectOption("select[name=material]", String(cfg.bricks));
    await page.fill("input[name=qty_per_house]", "230");
    await Promise.all([page.waitForNavigation(), page.click(".inv-form-row button:has-text('Add')")]);
    out.kitMessage = await page.$$eval(".messagelist li", (n) => n.map((p) => p.textContent.trim()));
    out.kitAfter = await page.$$eval(".inv-table tbody tr", (n) => n.length);
    await shot(page, "kits");
  },

  /* 12. 1366×768: no horizontal scroll anywhere; the sticky header never covers the field in use */
  /* Bill entry switch: the trial line on every page, then a trial bill made real once the switch says Both live. */
  async trialline(page) {
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    out.overviewBanner = await page.$$eval(".inv-mode", (n) => n.length);
    await page.goto(cfg.base + "/invoices/new/" + cfg.vendor + "/");
    await waitChips(page);
    out.worksheetBanner = await page.$$eval("#inv-mode, #inv-practice", (n) => n.length);
    out.kind = squash(await page.textContent("#inv-kind"));
    await shot(page, "trial-new", false);
  },

  async makereal(page) {
    await page.goto(cfg.base + "/invoices/" + cfg.trial + "/");
    await waitLines(page);
    out.kindBefore = squash(await page.textContent("#inv-kind"));
    out.realTitle = await page.getAttribute("#inv-real", "title");
    out.buttons = await page.$$eval(".ws-head-actions button, #inv-real", (n) => n.filter((b) => !b.hidden).map((b) => b.id));
    await shot(page, "trial-bill", false);
    await click(page, "#inv-real");
    await modalOpen(page);
    await click(page, "#inv-modal-ok");
    await waitMessage(page, /real, entered/);
    out.kindAfter = squash(await page.textContent("#inv-kind"));
    out.realHidden = await page.$eval("#inv-real", (n) => n.hidden);
    await shot(page, "made-real", false);
  },

  /* Vendors and rates: add a vendor, switch it off, add a material, give it a rate, stop it. */
  async setup(page) {
    await page.goto(cfg.base + "/invoices/vendors/?city=" + cfg.city);
    out.vendorsTitle = squash(await page.textContent(".vd-list-head h2"));
    await click(page, "button:has-text('+ Add vendor')");
    await page.fill("#vd-add input[name=name]", "Om Traders");
    await page.fill("#vd-add input[name=gstin]", "27AGQPD9105P1ZT");
    await click(page, "#vd-add button:has-text('Add vendor')");
    await page.waitForSelector(".inv-popup");
    out.landedOn = page.url().replace(cfg.base, "");
    await click(page, "[data-close-popup]");
    const vendorId = out.landedOn.match(/rates\/(\d+)\//)[1];
    await page.goto(cfg.base + "/invoices/vendors/" + vendorId + "/?tab=details");
    await page.waitForSelector("text=On: new bills can be entered");
    out.vendorUrl = page.url().replace(cfg.base, "");
    await page.uncheck("input[name=is_active]");
    await click(page, ".inv-form-grid button:has-text('Save')");
    await page.waitForLoadState();
    out.state = squash(await page.textContent(".vd-title .inv-state"));
    await shot(page, "vendor", true);
    await page.goto(cfg.base + "/invoices/materials/");
    await click(page, "button:has-text('+ Add a material')");
    await page.fill("#mt-add input[name=name]", "Door frame");
    await page.selectOption("#mt-add select[name=phase]", "p3");
    await click(page, "#mt-add button:has-text('Add material')");
    await page.waitForLoadState();
    out.material = await page.$$eval("#inv-material-rows tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()).filter((t) => t.startsWith("Door frame")));
    await shot(page, "materials", true);
    await page.goto(cfg.base + "/invoices/rates/" + cfg.vendor + "/");
    out.ratesToday = await page.$$eval(".rt-item", (n) => n.length);
    await shot(page, "rates-before", true);
    await click(page, ".rt-item .rt-actions button:has-text('Stop')");
    await Promise.all([page.waitForNavigation(), page.click(".rt-panel:not([hidden]) button:has-text('Stop ')")]);
    out.ratesAfterStop = await page.$$eval("section:first-of-type .rt-item, .rt-main > section:nth-of-type(2) .rt-item", (n) => n.length);
    out.inUseTitle = (await page.$$eval(".rt-main h3", (n) => n.map((h) => h.textContent.replace(/\s+/g, " ").trim())))
      .find((text) => text.startsWith("Rates in use today"));
    out.stoppedTitle = squash(await page.textContent(".rt-main section:last-of-type h3"));
    await click(page, ".rt-item .rt-actions button:has-text('History')");
    out.versions = await page.$$eval(".rt-panel:not([hidden]) .rt-versions tbody tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    await shot(page, "rates", true);
  },

  /* A kit quantity changed on the bill: Edit quantities, type 3, Done editing asks the reason, enter, reopen. */
  async editqty(page) {
    await page.goto(cfg.base + "/invoices/new/" + cfg.navkar + "/");
    await waitChips(page);
    await addReady(page);
    await waitLines(page);
    out.editVisible = !(await page.$eval("#inv-edit-qty", (b) => b.hidden));
    await click(page, "#inv-edit-qty");
    await page.waitForSelector(".ws-cell-input");
    out.note = squash(await page.textContent("#ws-edit-note"));
    out.focused = await page.evaluate(() => document.activeElement && document.activeElement.dataset.key);
    out.columns = await page.$$eval("#ws-editor-table thead th", (n) => n.map((th) => th.textContent.trim()));
    out.inputs = await page.$$eval("#ws-editor tr.ws-grid-row", (n) => n.map((q) => q.textContent.replace(/\s+/g, " ").trim()));
    out.cancelVisible = await page.isVisible("#inv-edit-cancel");
    const key = "hh-1:" + cfg.pan;
    await page.fill(".ws-cell-input[data-key='" + key + "']", "3");
    await page.waitForTimeout(900);
    out.stillFocused = await page.evaluate(() => document.activeElement && document.activeElement.dataset.key);
    out.totalsAfter = await page.$$eval("#ws-editor-table tfoot td", (n) => n.map((td) => td.textContent.trim()));
    out.summary = squash(await page.textContent("#ws-editor-summary"));
    out.changedCell = await page.$eval(".ws-cell-input[data-key='" + key + "']", (input) => input.parentNode.classList.contains("is-changed"));
    await shot(page, "editing", false);
    await click(page, "#inv-edit-qty");
    await modalOpen(page);
    out.dialog = await modalText(page);
    out.okWithoutReason = await (async () => { await click(page, "#inv-modal-ok"); await page.waitForTimeout(300);
      return squash(await page.textContent("#inv-modal-body")); })();
    await page.selectOption("#inv-qty-reason", "other");
    await page.fill("#inv-modal-body textarea", "Paper shows 3 pans");
    await shot(page, "reason", false);
    await click(page, "#inv-modal-ok");
    await page.waitForTimeout(1200);
    await waitLines(page);
    out.lines = await lines(page);
    out.remarks = await page.$$eval("#inv-remarks .inv-remark", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    await typeIn(page, "#inv-number", "NV/77");
    await typeIn(page, "#inv-total", money(await system(page)).toFixed(2));
    await page.waitForTimeout(800);
    await page.keyboard.press("Control+s");
    out.message = await waitMessage(page, /Bill entered|refused|cannot|not|differs/i);
    out.enteredPopup = await closeEntered(page);
    await page.waitForTimeout(1000);
    await page.reload();
    await waitLines(page);
    out.reopened = await lines(page);
    await shot(page, "reopened", false);
  },

  /* Rates from Excel: download the format, upload a file, see the check, save. */
  async rateupload(page) {
    await page.goto(cfg.base + "/invoices/rates/" + cfg.vendor + "/?added=1");
    out.popup = squash(await page.textContent(".inv-popup h2"));
    await click(page, "[data-close-popup]");
    out.popupHidden = await page.$eval(".inv-popup", (n) => n.hidden);
    const [download] = await Promise.all([page.waitForEvent("download"), page.click(".rt-tools a:has-text('Download the format')")]);
    out.formatName = download.suggestedFilename();
    await shot(page, "tools", false);
    await Promise.all([page.waitForNavigation(), page.setInputFiles("#rt-file", cfg.upload)]);
    out.check = await page.$$eval(".rt-check tbody tr", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    out.checkTitle = squash(await page.textContent(".rt-check h3"));
    await shot(page, "check", true);
    await Promise.all([page.waitForNavigation(), page.click(".rt-check button:has-text('Save')")]);
    out.saved = await page.$$eval(".messagelist li", (n) => n.map((p) => p.textContent.trim()));
    out.rows = await page.$$eval(".rt-item .rt-row", (n) => n.map((r) => r.textContent.replace(/\s+/g, " ").trim()));
    await shot(page, "after", true);
  },

  /* Verification desk: one Verify passes the challan and its houses at once; Verify all lists every paper with a switch. */
  async vfdesk(page) {
    const open = async () => {
      await page.goto(cfg.base + cfg.household);
      await page.click("[data-vf-review='" + cfg.challan + "']");
      await page.waitForSelector("#vf-panel-foot [data-do]");
      await page.waitForTimeout(1200);
    };
    await open();
    await page.click("#vf-panel-foot [data-do='verify']");
    await page.waitForTimeout(1500);
    out.askedOnVerify = await page.$$eval("#vf-panel-foot .vf-confirm", (n) => n.length);
    await shot(page, "after-verify", false);
  },

  async vfall(page) {
    await page.goto(cfg.base + cfg.household);
    await page.click("[data-vf-review='" + cfg.challan + "']");
    await page.waitForSelector("#vf-panel-foot [data-do]");
    for (let step = 0; step < 6; step += 1) { await page.waitForTimeout(700); await page.keyboard.press("ArrowRight"); }
    await page.waitForTimeout(800);
    await page.click("#vf-panel-foot [data-do='all']");
    await page.waitForSelector("#vf-panel-foot .vf-pick");
    out.list = await page.$$eval("#vf-panel-foot .vf-pick li", (n) => n.map((li) => li.textContent.trim()));
    out.allOn = await page.$$eval("#vf-panel-foot [data-pick]", (n) => n.every((box) => box.checked));
    await shot(page, "list", false);
    await page.click("#vf-panel-foot .vf-pick li:last-child label");
    out.button = squash(await page.textContent("#vf-pick-go"));
    await page.click("#vf-pick-go");
    await page.waitForTimeout(2000);
  },

  async menu(page) {
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    out.items = await page.$$eval("#shelter-nav .side-item", (n) => n.map((a) => [a.querySelector(".side-text").textContent.trim(),
      (a.querySelector(".new-badge") || { textContent: "" }).textContent.trim()]));
    out.labels = await page.$$eval("#shelter-nav .side-label", (n) => n.map((l) => l.textContent.trim()));
  },

  /* Overview's fourth tile, the list behind it (skeleton, rows, filters, whole-number search, download), the note on the bill */
  async notgiven(page) {
    const rows = () => page.$$eval("#inv-ng-rows tr", (n) => n.map((r) => [...r.cells].map((c) => c.textContent.trim())));
    const loaded = async () => { await page.waitForSelector("#inv-ng-card[aria-busy=false]", { timeout: 10000 });
      return { rows: await rows(), count: squash(await page.textContent("#inv-ng-count")), url: page.url().replace(cfg.base, ""),
        file: await page.getAttribute("#inv-ng-file", "href") }; };
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    out.tile = squash(await page.textContent(".inv-tile:nth-child(4)"));
    out.overviewWidth = await width(page);
    await shot(page, "overview");
    await page.route("**/completed-not-given.json*", async (route) => { await new Promise((done) => setTimeout(done, 500)); await route.continue(); });
    await page.focus(".inv-tile:nth-child(4)");
    await Promise.all([page.waitForNavigation(), page.keyboard.press("Enter")]);
    out.skeletons = await page.$$eval("#inv-ng-rows .inv-skeleton", (n) => n.length);
    await shot(page, "loading");
    out.first = await loaded();
    out.xss = await page.evaluate(() => [!!window.__xss, document.querySelectorAll("#inv-ng-rows b, #inv-ng-rows img, #inv-ng-rows script").length]);
    out.listWidth = await width(page);
    await shot(page, "list");
    await page.unroute("**/completed-not-given.json*");
    await page.fill("input[name=house]", "42");
    await page.waitForFunction(() => /house=42/.test(window.location.search), null, { timeout: 5000 });
    out.search = await loaded();
    await page.reload();
    out.reloaded = await loaded();
    await page.fill("input[name=house]", "");
    await page.press("input[name=house]", "Enter");
    await loaded();
    await page.selectOption("select[name=bill]", "yes");
    out.billed = await loaded();
    out.billLink = await page.getAttribute("#inv-ng-rows a", "href");
    await page.selectOption("select[name=bill]", "");
    await page.selectOption("select[name=cycle]", "all");
    out.every = await loaded();
    await page.selectOption("select[name=phase]", "p2");
    out.none = await loaded();
    out.clear = await page.isVisible("#inv-ng-clear");
    await shot(page, "nothing");
    await page.route("**/completed-not-given.json*", (route) => route.abort());
    await page.selectOption("select[name=phase]", "");
    out.broken = await loaded();
    await page.unroute("**/completed-not-given.json*");
    await page.click("#inv-ng-rows button");
    out.again = await loaded();
    await worksheet(page);
    await waitLines(page);
    out.note = (await page.$$eval("#inv-remarks .inv-remark", (n) => n.map((r) => [r.className, r.textContent.replace(/\s+/g, " ").trim()])))
      .filter((r) => /Completed,/.test(r[1]));
    await page.$eval("#inv-remarks", (n) => n.scrollIntoView());
    await shot(page, "bill", false);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(cfg.base + "/invoices/?city=" + cfg.city);
    out.phoneOverview = await width(page);
    await shot(page, "phone-overview", false);
    await page.goto(cfg.base + "/invoices/completed-not-given/?city=" + cfg.city);
    await loaded();
    out.phoneList = await width(page);
    await shot(page, "phone-list");
  },

  async viewport(page) {
    out.pages = {};
    const urls = { overview: "/invoices/?city=" + cfg.city, desk: "/invoices/new/?city=" + cfg.city, bills: "/invoices/bills/?city=" + cfg.city,
      toBill: "/invoices/to-bill/?city=" + cfg.city, requests: "/invoices/requests/", downloads: "/invoices/downloads/?city=" + cfg.city,
      rates: "/invoices/rates/" + cfg.vendor + "/", kits: "/invoices/kits/" + cfg.city + "/" };
    for (const name of Object.keys(urls)) {
      await page.goto(cfg.base + urls[name]);
      await page.waitForTimeout(200);
      out.pages[name] = await width(page);
      await shot(page, name, false);
    }
    await worksheet(page);
    await waitLines(page);
    await page.fill("#inv-number", "SK/600");
    await page.waitForTimeout(800);
    await page.click("#inv-before summary");
    await page.waitForTimeout(300);
    out.pages.worksheet = await width(page);
    const covered = (id) => page.evaluate((target) => {
      const box = document.getElementById(target).getBoundingClientRect();
      const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      return hit !== document.getElementById(target);
    }, id);
    out.covered = {};
    for (const id of ["inv-number", "inv-total", "inv-toilet"]) {
      await page.focus("#" + id);
      await page.waitForTimeout(400);
      out.covered[id] = await covered(id);
    }
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForTimeout(300);
    out.headVisibleAtBottom = await page.evaluate(() => { const head = document.querySelector(".ws-head").getBoundingClientRect();
      return head.top >= 0 && head.bottom <= window.innerHeight; });
    await shot(page, "worksheet-bottom", false);
    out.head = await page.$$eval(".ws-head-actions button", (n) => n.filter((b) => !b.hidden).map((b) => [b.id, Math.round(b.getBoundingClientRect().right)]));
  },
};

(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1366, height: 768 }, acceptDownloads: true, timezoneId: "Asia/Kolkata" });
  await context.addCookies([{ name: "sessionid", value: cfg.session, domain: "localhost", path: "/", httpOnly: true, secure: false }]);
  const page = await context.newPage();
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") { out.console.push(m.type() + ": " + m.text()); } });
  page.on("pageerror", (e) => out.pageErrors.push(String(e)));
  page.on("response", (r) => { if (r.status() >= 400) { out.failed.push(r.status() + " " + r.request().method() + " " + r.url().replace(cfg.base, "")); } });
  try {
    await flows[flow](page);
  } catch (error) {
    out.error = String(error && error.stack || error).split("\n").slice(0, 4).join(" | ");
    try { await shot(page, "error"); } catch (e) { /* ignore */ }
    try { out.messageAtError = await message(page); } catch (e) { /* ignore */ }
  }
  out.clicks = out.clicks || clicks; out.keys = out.keys || keys;
  await browser.close();
  console.log("RESULT " + JSON.stringify(out));
})();
