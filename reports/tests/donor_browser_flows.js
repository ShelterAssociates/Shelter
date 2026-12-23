/* Browser flows for the donor card editor (test_donor_browser.py). Usage: node donor_browser_flows.js <flow> '<json config>'; prints "RESULT <json>". */
const { chromium } = require("playwright");

const flow = process.argv[2];
const cfg = JSON.parse(process.argv[3]);
const out = { flow, console: [], pageErrors: [], failed: [] };
const squash = (text) => String(text || "").replace(/\s+/g, " ").trim();

async function marks(page) {
  return page.evaluate((field) => {
    const box = document.querySelector('.dc-number[data-field="' + field + '"]');
    const note = document.querySelector('[data-late-for="' + field + '"]');
    return {
      outlined: box.classList.contains("dc-late"),
      note: note.querySelector("[data-late-words]").textContent,
      noteHidden: note.hidden,
      summary: !document.getElementById("dc-late-summary").hidden,
      status: document.getElementById("dc-status").textContent.trim(),
    };
  }, cfg.field);
}

async function openEditor(browser) {
  const context = await browser.newContext({ viewport: { width: 1366, height: 768 } });
  await context.addCookies([{ name: "sessionid", value: cfg.session, url: cfg.base }]);
  const page = await context.newPage();
  page.on("console", (message) => { if (message.type() === "error") out.console.push(message.text()); });
  page.on("pageerror", (error) => out.pageErrors.push(String(error)));
  page.on("requestfailed", (request) => out.failed.push(request.url()));
  await page.goto(cfg.base + "/reports/donor-report/" + cfg.month + "/");
  await page.waitForFunction(() => !document.getElementById("dc-broken"), null, { timeout: 15000 });
  return page;
}

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await openEditor(browser);
    // The box sits in Work progress, which starts closed.
    await page.evaluate((field) => {
      document.querySelector('.dc-number[data-field="' + field + '"]').closest("details").open = true;
    }, cfg.field);
    if (flow === "checker") {
      out.before = await marks(page);
      out.before.note = squash(out.before.note);
      await page.screenshot({ path: cfg.shots + "/checker-before.png", fullPage: true });
      await page.click('[data-seen="' + cfg.field + '"]');
      await page.waitForFunction(() => document.getElementById("dc-late-summary").hidden, null, { timeout: 10000 });
      const after = await marks(page);
      out.after = { outlined: after.outlined, noteHidden: after.noteHidden, summary: after.summary, status: after.status };
      await page.evaluate(() => { document.getElementById("dc-readings").open = true; });
      await page.waitForSelector("#dc-readings-list .dc-reading", { timeout: 10000 });
      out.readings = squash(await page.textContent("#dc-readings-list"));
      await page.screenshot({ path: cfg.shots + "/checker-after.png", fullPage: true });
      await page.reload();
      await page.waitForFunction(() => !document.getElementById("dc-broken"), null, { timeout: 15000 });
      out.afterReload = await marks(page);
    } else {
      const seen = await marks(page);
      out.outlined = seen.outlined;
      out.note = squash(seen.note);
      out.seenButtons = await page.$$eval("[data-seen]", (nodes) => nodes.length);
      await page.screenshot({ path: cfg.shots + "/staff.png", fullPage: true });
    }
  } catch (error) {
    out.error = String(error && error.stack || error);
  } finally {
    await browser.close();
    console.log("RESULT " + JSON.stringify(out));
  }
})();
