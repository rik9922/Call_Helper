/**
 * Call_Helper Gate 9 — Privacy, Consent & Compliance UI Playwright Verification.
 *
 * Verifies:
 *   1. Dialer 112 emergency banner renders and disables Call Now.
 *   2. Privacy & Compliance tab displays DoT posture, records emergency_112_disclosure consent,
 *      and renders the audit row in [data-testid="consent-audit-table"].
 *   3. DPDP Section 11 Export returns scoped account 1001 bundle (no password_hash, >=1 consent,
 *      >=1 CDR with orig_public_ip populated) and renders [data-testid="dpdp-export-summary"].
 *   4. Zero console errors and zero uncaught page errors.
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../..");
const envPath = path.join(repoRoot, "infra/.env");
const BASE_URL = process.env.WEB_DIALER_URL || "https://localhost:3000";

function loadEnv(filePath) {
  const env = {};
  for (const raw of fs.readFileSync(filePath, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const idx = line.indexOf("=");
    env[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
  }
  return env;
}

function resolveCachedChromium() {
  if (process.env.PLAYWRIGHT_EXECUTABLE_PATH) return process.env.PLAYWRIGHT_EXECUTABLE_PATH;
  const cacheDir = path.join(process.env.HOME || "", "Library/Caches/ms-playwright");
  if (!fs.existsSync(cacheDir)) return undefined;
  const dirs = fs
    .readdirSync(cacheDir)
    .filter((d) => /^chromium-\d+$/.test(d))
    .sort((a, b) => Number(b.split("-")[1]) - Number(a.split("-")[1]));
  for (const d of dirs) {
    const candidate = path.join(
      cacheDir,
      d,
      "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    );
    if (fs.existsSync(candidate)) return candidate;
  }
  return undefined;
}

async function main() {
  const env = loadEnv(envPath);
  const browser = await chromium.launch({
    headless: true,
    executablePath: resolveCachedChromium(),
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
  });
  const consoleErrors = [];
  const pageErrors = [];

  try {
    const ctx = await browser.newContext({ ignoreHTTPSErrors: false, acceptDownloads: true });
    const page = await ctx.newPage();
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await page.evaluate(async () => {
      await fetch("/api/auth/session", { method: "DELETE" }).catch(() => {});
      window.localStorage.clear();
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("#auth-identifier", { timeout: 15000 });
    await page.fill("#auth-identifier", "1001");
    await page.fill("#auth-password", env.SIP_PASS_1001);
    await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
    await page.waitForSelector("#dial-target", { timeout: 20000 });

    // 1. Verify Dialer 112 guard
    await page.fill("#dial-target", "112");
    await page.waitForSelector('[data-testid="emergency-112-banner"]', { timeout: 5000 });
    const disabled = await page.getByRole("button", { name: /Call Now/i }).isDisabled();
    if (!disabled) throw new Error("112 Call Now button should be disabled");
    console.log("[PASS] 1. Dialer 112 banner visible and Call Now disabled");

    // 2. Switch to Privacy & Compliance tab & grant consent
    await page.getByRole("button", { name: /Privacy & Compliance/i }).click();
    await page.waitForSelector('[data-testid="consent-grant-emergency_112_disclosure"]', { timeout: 10000 });
    await page.click('[data-testid="consent-grant-emergency_112_disclosure"]');
    await page.waitForFunction(
      () => {
        const tbl = document.querySelector('[data-testid="consent-audit-table"]');
        return tbl && tbl.textContent && tbl.textContent.includes("emergency_112_disclosure") && tbl.textContent.includes("GRANTED");
      },
      { timeout: 10000 }
    );
    console.log("[PASS] 2. DPDP consent recorded and visible in audit table");

    // 3. Trigger DPDP Section 11 Export and validate response JSON
    const exportRespPromise = page.waitForResponse(
      (r) => r.url().includes("/api/v1/auth/export") && r.request().method() === "GET",
      { timeout: 10000 }
    );
    await page.click('[data-testid="dpdp-export-btn"]');
    const exportResp = await exportRespPromise;
    if (exportResp.status() !== 200) throw new Error(`Export returned HTTP ${exportResp.status()}`);
    const body = await exportResp.json();
    await page.waitForSelector('[data-testid="dpdp-export-summary"]', { timeout: 10000 });
    if (body?.subscriber?.account_code !== "1001") throw new Error("Export account_code mismatch");
    if ("password_hash" in (body?.subscriber || {})) throw new Error("Export leaked password_hash!");
    if (!Array.isArray(body?.consents) || body.consents.length < 1) throw new Error("Export missing consents");
    const origIpCount = (body?.cdrs || []).filter((c) => Boolean(c.orig_public_ip)).length;
    if (origIpCount < 1) throw new Error("Export has 0 CDRs with orig_public_ip");
    console.log(
      `[PASS] 3. DPDP export verified (account=1001, consents=${body.consents.length}, cdrs=${body.cdrs.length}, orig_ip_populated=${origIpCount}, password_hash=absent)`
    );

    if (consoleErrors.length > 0 || pageErrors.length > 0) {
      throw new Error(`Console/page errors detected: ${JSON.stringify({ consoleErrors, pageErrors })}`);
    }
    console.log("[PASS] 4. Zero console errors and zero uncaught page errors");
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
