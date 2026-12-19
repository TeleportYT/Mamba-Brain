// UI smoke test (CI e2e job): sign in through the real login form, open every page at the smallest supported
// screen (1366x768) and the common large one (1680x1000), and fail on a browser console error, a failed API
// call, an error toast, a page wider than the window, or a page that rendered (almost) nothing.
//
//   BASE=https://localhost:9443 OUT=ci/out node ci/ui-smoke.mjs
//
// Screenshots of every page go to $OUT/ui/, so a reviewer can see what CI saw.
import { mkdirSync } from "node:fs";
import { chromium } from "playwright";

const BASE = process.env.BASE || "https://localhost";
const OUT = (process.env.OUT || "ci/out") + "/ui";
const USER = process.env.SMOKE_USER || "admin";
const PASS = process.env.SMOKE_PASS || "mamba";
const PAGES = [
  // path, text that must appear once the page has its data, minimum visible characters
  ["/", /critical/i, 400],
  ["/brain", /knowledge|brain/i, 200],
  ["/sources", /source/i, 200],
  ["/sites", /site/i, 200],
  ["/access", /access/i, 150],
  ["/health", /vault|database/i, 200],
  ["/tac", /tac|report/i, 150],
];
const SIZES = [[1366, 768], [1680, 1000]];

mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
const problems = [];
for (const [w, h] of SIZES) {
  const ctx = await browser.newContext({ viewport: { width: w, height: h }, ignoreHTTPSErrors: true });
  const page = await ctx.newPage();
  let where = "login";
  page.on("console", (m) => {
    // the browser also logs a failed request as a console error: those are reported once, below
    if (m.type() === "error" && !/Failed to load resource/.test(m.text())) problems.push(`${w}px ${where}: console: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`${w}px ${where}: page error: ${e.message}`));
  page.on("response", (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith("/api/") && r.status() >= 500) problems.push(`${w}px ${where}: ${r.status()} ${u.pathname}`);
  });

  await page.goto(`${BASE}/login`);
  await page.getByPlaceholder(/username/i).fill(USER);
  await page.getByPlaceholder(/password/i).fill(PASS);
  await page.keyboard.press("Enter");
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 20000 });

  for (const [path, mustSee, minChars] of PAGES) {
    where = path;
    await page.goto(`${BASE}${path}`);
    try {
      await page.waitForLoadState("networkidle", { timeout: 20000 });
    } catch { /* live pages keep an SSE stream open: networkidle may never come */ }
    try {
      await page.getByText(mustSee).first().waitFor({ timeout: 15000 });
    } catch {
      problems.push(`${w}px ${path}: never showed ${mustSee}`);
    }
    await page.waitForTimeout(1500);
    const s = await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth - window.innerWidth,
      chars: document.body.innerText.replace(/\s+/g, " ").length,
      toasts: [...document.querySelectorAll('[aria-live="polite"] [role="alert"]')].map((e) => e.textContent),
      onLogin: location.pathname.startsWith("/login"),
    }));
    if (s.onLogin) problems.push(`${w}px ${path}: sent back to the login page`);
    if (s.overflow > 1) problems.push(`${w}px ${path}: page is ${s.overflow}px wider than the window`);
    if (s.chars < minChars) problems.push(`${w}px ${path}: only ${s.chars} characters rendered`);
    for (const t of s.toasts) problems.push(`${w}px ${path}: error toast: ${t}`);
    await page.screenshot({ path: `${OUT}/${path === "/" ? "home" : path.slice(1)}-${w}.png` });
  }
  await ctx.close();
}
await browser.close();
if (problems.length) {
  console.error(`UI SMOKE FAILED (${problems.length}):\n` + problems.map((p) => "  " + p).join("\n"));
  process.exit(1);
}
console.log(`UI SMOKE PASSED: ${PAGES.length} pages at ${SIZES.map(([w, h]) => `${w}x${h}`).join(" and ")}, screenshots in ${OUT}`);
