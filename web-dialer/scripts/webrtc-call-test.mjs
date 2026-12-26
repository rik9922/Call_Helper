/**
 * Automated 2-browser WebRTC call test (/webrtc-call-test).
 * Reads credentials from ../infra/.env (zero hardcoded secrets).
 * Launches two isolated Chromium contexts with fake audio streams, verifies:
 *   1. User A (1001) & User B (1002) log in via SIM-less auth and register over WSS
 *   2. Call A -> B answers, ICE connects, RTP audio bytes/packets flow BOTH directions (increasing deltas)
 *   3. Clean hangup returns both tabs to IDLE
 *   4. Call A -> +919999000001 shows "Mock Carrier Fallback", auto-answers, ICE connects, RTP flows BOTH directions
 *   5. Zero console/page errors
 */

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const envPath = path.resolve(__dirname, "../../infra/.env");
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

async function loginAndRegister(page, account, password, label) {
  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
  await page.fill("#auth-identifier", account);
  await page.fill("#auth-password", password);
  await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
  await page.waitForSelector('[data-testid="reg-status"]', { timeout: 15000 });
  await page.waitForFunction(
    () => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
    { timeout: 20000 }
  );
  console.log(`[PASS] ${label} (${account}) logged in and REGISTERED over ${await page.evaluate(() => window.__CALLHELPER_WEBRTC__.wssUrl)}`);
}

async function waitForRtpFlow(page, label) {
  await page.waitForFunction(
    () => {
      const t = window.__CALLHELPER_WEBRTC__?.telemetry;
      return (
        t &&
        (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") &&
        t.packetsSent > 0 &&
        t.packetsReceived > 0
      );
    },
    { timeout: 20000 }
  );
  const t1 = await page.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
  await page.waitForTimeout(3000);
  const t2 = await page.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);

  const txDeltaPkts = t2.packetsSent - t1.packetsSent;
  const rxDeltaPkts = t2.packetsReceived - t1.packetsReceived;
  const txDeltaBytes = t2.bytesSent - t1.bytesSent;
  const rxDeltaBytes = t2.bytesReceived - t1.bytesReceived;

  const ok =
    (t2.iceConnectionState === "connected" || t2.iceConnectionState === "completed") &&
    txDeltaPkts > 0 &&
    rxDeltaPkts > 0 &&
    txDeltaBytes > 0 &&
    rxDeltaBytes > 0;

  console.log(
    `[${ok ? "PASS" : "FAIL"}] ${label}: ice=${t2.iceConnectionState}, conn=${t2.connectionState}, ` +
      `pair="${t2.candidatePairType}", codec=${t2.codec}, rtt=${t2.rttMs}ms, loss=${t2.packetLossPct}%, ` +
      `txDelta=+${txDeltaPkts}pkts/+${txDeltaBytes}B, rxDelta=+${rxDeltaPkts}pkts/+${rxDeltaBytes}B`
  );
  if (!ok) {
    throw new Error(`RTP flow check failed on ${label}: ${JSON.stringify({ t1, t2 })}`);
  }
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
    const candidate = path.join(cacheDir, d, "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing");
    if (fs.existsSync(candidate)) return candidate;
  }
  return undefined;
}

async function main() {
  const env = loadEnv(envPath);
  const consoleErrors = [];
  const pageErrors = [];
  const executablePath = resolveCachedChromium();

  const browser = await chromium.launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      "--autoplay-policy=no-user-gesture-required",
    ],
  });

  try {
    const ctxA = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const ctxB = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const pageA = await ctxA.newPage();
    const pageB = await ctxB.newPage();

    for (const [name, p] of [["A", pageA], ["B", pageB]]) {
      p.on("console", (msg) => {
        if (msg.type() === "error") consoleErrors.push(`[${name}] ${msg.text()}`);
      });
      p.on("pageerror", (err) => pageErrors.push(`[${name}] ${err.message}`));
    }

    console.log("=== STEP 1: Login & WSS Register (Isolated Contexts A & B) ===");
    await Promise.all([
      loginAndRegister(pageA, "1001", env.SIP_PASS_1001, "Context A"),
      loginAndRegister(pageB, "1002", env.SIP_PASS_1002, "Context B"),
    ]);
    await pageA.waitForTimeout(1500);

    console.log("\n=== STEP 2: Internal WebRTC Call A (1001) -> B (1002) [Free IP / ENUM] ===");
    await pageA.fill("#dial-target", "1002");
    await pageA.waitForSelector('[data-testid="route-badge"]', { timeout: 5000 });
    const badgeAB = await pageA.locator('[data-testid="route-badge"]').innerText();
    console.log(`[INFO] Route badge for 1002: ${badgeAB.replace(/\s+/g, " ").trim()}`);
    if (!badgeAB.includes("Free IP / ENUM")) {
      throw new Error(`Expected Free IP / ENUM badge for 1002, got: ${badgeAB}`);
    }

    await pageA.getByRole("button", { name: /Call Now/i }).click();
    await pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 15000 });
    console.log("[PASS] Context B received INCOMING call notification");

    await pageB.getByRole("button", { name: /^Answer$/i }).click();
    await Promise.all([
      pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
      pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
    ]);
    console.log("[PASS] Call A -> B ESTABLISHED on both peers");

    await Promise.all([
      waitForRtpFlow(pageA, "A->B (Caller A)"),
      waitForRtpFlow(pageB, "A->B (Callee B)"),
    ]);

    // Clean hangup from A
    await pageA.getByRole("button", { name: /^Hangup$/i }).click();
    await Promise.all([
      pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
    ]);
    console.log("[PASS] Clean hangup returned both A and B to IDLE");

    console.log("\n=== STEP 3: Mock Carrier Trunk Call A (1001) -> +919999000001 ===");
    await pageA.fill("#dial-target", "+919999000001");
    await pageA.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Mock Carrier Fallback"),
      { timeout: 5000 }
    );
    const badgeCarrier = await pageA.locator('[data-testid="route-badge"]').innerText();
    console.log(`[PASS] Route badge for +919999000001: ${badgeCarrier.replace(/\s+/g, " ").trim()}`);

    await pageA.getByRole("button", { name: /Call Now/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    console.log("[PASS] Call A -> +919999000001 ESTABLISHED (mock carrier auto-answer echo)");

    await waitForRtpFlow(pageA, "A->+919999000001 (Caller A)");

    await pageA.getByRole("button", { name: /^Hangup$/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    console.log("[PASS] Clean hangup from mock carrier call");

    console.log("\n=== STEP 4: Console & Page Error Audit ===");
    if (consoleErrors.length > 0 || pageErrors.length > 0) {
      console.error("Console errors:", consoleErrors);
      console.error("Page errors:", pageErrors);
      process.exitCode = 1;
    } else {
      console.log("[PASS] Zero console errors and zero uncaught page errors!");
    }

    await ctxA.close();
    await ctxB.close();
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
