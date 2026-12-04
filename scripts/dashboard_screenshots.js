// Screenshot check of the dashboard: every tab renders without console errors.
//   python scripts/demo_db.py data/demo.db
//   python -m hedge_scanner --db data/demo.db dashboard &
//   node scripts/dashboard_screenshots.js http://127.0.0.1:8765/ docs/img [dark]
// Needs Playwright with Chromium (`npm i playwright`); exits 1 on any console/page error.
const { chromium } = require("playwright");

(async () => {
  const [base = "http://127.0.0.1:8765/", outdir = "docs/img", scheme = "light"] = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 820 }, deviceScaleFactor: 1, colorScheme: scheme });
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  for (const tab of ["scanner", "history", "matches", "positions", "analysis"]) {
    await page.goto(`${base}#${tab}`);
    await page.waitForLoadState("networkidle");
    await page.waitForTimeout(300);
    const err = await page.$(".error");
    if (err) errors.push(`${tab}: ${await err.textContent()}`);
    const suffix = scheme === "light" ? "" : `-${scheme}`;
    await page.screenshot({ path: `${outdir}/dashboard-${tab}${suffix}.png`, fullPage: process.env.FULL === "1" });
  }
  await browser.close();
  if (errors.length) { console.error("ERRORS:\n" + errors.join("\n")); process.exit(1); }
  console.log("ok: 5 tabs, no console errors");
})();
