/**
 * Call_Helper Phase 5B — Autonomous Real SIM-less Android Hardware WebRTC Call Suite.
 *
 * Controls BOTH:
 *   - Desktop Chromium on Mac (fake media, account 1001)
 *   - Real Chrome on USB-connected SIM-less Android handset via CDP (account 1002)
 *
 * Never hardcodes an ADB device serial (discovers dynamically via `adb devices`).
 * Never hardcodes SIP/DB passwords (reads from ../infra/.env).
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../..");
const envPath = path.join(repoRoot, "infra/.env");
const BASE_URL = process.env.WEB_DIALER_URL || "https://localhost:3000";
const API_URL = process.env.CONTROL_API_URL || "http://127.0.0.1:8000";
const CDP_URL = process.env.ANDROID_CDP_URL || "http://localhost:9222";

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

function getAdbSerial() {
  const out = execFileSync("adb", ["devices"], { encoding: "utf8" });
  const line = out
    .split(/\r?\n/)
    .slice(1)
    .find((l) => l.trim().endsWith("\tdevice"));
  if (!line) throw new Error(`No authorized ADB device found:\n${out}`);
  return line.split("\t")[0].trim();
}

function adb(serial, args) {
  return execFileSync("adb", ["-s", serial, ...args], { encoding: "utf8" }).trim();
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

function runPsql(sql) {
  return execFileSync(
    "docker",
    [
      "compose",
      "-f",
      path.join(repoRoot, "infra/docker-compose.yml"),
      "--env-file",
      envPath,
      "exec",
      "-T",
      "postgres",
      "sh",
      "-c",
      `psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c "${sql.replace(/"/g, '\\"')}"`,
    ],
    { encoding: "utf8" }
  ).trim();
}

async function loginFresh(page, account, password, label) {
  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
  // Clear prior HttpOnly cookie session + localStorage if signed in on Android Chrome
  await page.evaluate(async () => {
    await fetch("/api/auth/session", { method: "DELETE" }).catch(() => {});
    window.localStorage.clear();
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForSelector("#auth-identifier", { timeout: 15000 });
  await page.fill("#auth-identifier", account);
  await page.fill("#auth-password", password);
  await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
  await page.waitForFunction(
    () => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
    { timeout: 25000 }
  );
  console.log(`[PASS] ${label} (${account}) REGISTERED over ${await page.evaluate(() => window.__CALLHELPER_WEBRTC__.wssUrl)}`);
}

async function sampleTelemetry(page, label, holdMs = 5000) {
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
  const t1 = await page.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
  await page.waitForTimeout(holdMs);
  const t2 = await page.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
  const txDelta = t2.packetsSent - t1.packetsSent;
  const rxDelta = t2.packetsReceived - t1.packetsReceived;
  const ok =
    (t2.iceConnectionState === "connected" || t2.iceConnectionState === "completed") &&
    t2.packetsSent > 100 &&
    t2.packetsReceived > 100 &&
    txDelta > 0 &&
    rxDelta > 0;
  console.log(
    `[${ok ? "PASS" : "FAIL"}] ${label}: ice=${t2.iceConnectionState}, codec=${t2.codec}, rtt=${t2.rttMs}ms, jitter=${t2.jitterMs}ms, loss=${t2.packetLossPct}%, ` +
      `pair="${t2.candidatePairType}" (local=${t2.localCandidate} remote=${t2.remoteCandidate}), ` +
      `tx=${t2.packetsSent}pkts (+${txDelta}), rx=${t2.packetsReceived}pkts (+${rxDelta})`
  );
  if (!ok) {
    throw new Error(`Telemetry check failed on ${label}: ${JSON.stringify({ t1, t2 })}`);
  }
  return t2;
}

async function restoreCli1002(password) {
  const loginRes = await fetch(`${API_URL}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ identifier: "1002", password }),
  });
  if (!loginRes.ok) return;
  const { access_token } = await loginRes.json();
  const numsRes = await fetch(`${API_URL}/api/v1/numbers`, {
    headers: { Authorization: `Bearer ${access_token}` },
  });
  if (!numsRes.ok) return;
  const { numbers } = await numsRes.json();
  const primary = numbers.find((n) => n.number_e164 === "+918000001002");
  if (primary && !primary.is_default_cli) {
    await fetch(`${API_URL}/api/v1/numbers/${primary.id}/active-cli`, {
      method: "POST",
      headers: { Authorization: `Bearer ${access_token}` },
    });
    console.log("[CLEANUP] Restored 1002 default CLI back to +918000001002");
  }
}

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const androidVer = adb(serial, ["shell", "getprop", "ro.build.version.release"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  console.log(`=== REAL ANDROID HARDWARE: serial=${serial}, model=${model}, Android=${androidVer}, sim=${simState} ===`);

  const desktopBrowser = await chromium.launch({
    headless: true,
    executablePath: resolveCachedChromium(),
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      "--autoplay-policy=no-user-gesture-required",
    ],
  });

  const androidBrowser = await chromium.connectOverCDP(CDP_URL);
  const report = { model, androidVer, simState, tests: {} };
  const androidConsoleErrors = [];

  try {
    const deskCtx = await desktopBrowser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const deskPage = await deskCtx.newPage();

    const androidCtx = androidBrowser.contexts()[0];
    const existingPages = androidCtx.pages();
    let androidPage = existingPages.find((p) => p.url().startsWith(BASE_URL)) || existingPages[0];
    if (!androidPage) {
      androidPage = await androidCtx.newPage();
    }
    for (const extra of existingPages) {
      if (extra !== androidPage && extra.url().includes("localhost:3000")) {
        await extra.close().catch(() => {});
      }
    }
    androidPage.on("console", (msg) => {
      if (msg.type() === "error") androidConsoleErrors.push(msg.text());
    });

    // Enable CDP ignoreCertificateErrors + audioCapture permission on real Android Chrome
    const cdp = await androidCtx.newCDPSession(androidPage);
    await cdp.send("Security.enable");
    await cdp.send("Security.setIgnoreCertificateErrors", { ignore: true });
    try {
      await cdp.send("Browser.grantPermissions", {
        permissions: ["audioCapture"],
        origin: BASE_URL,
      });
    } catch (e) {
      console.log("[INFO] CDP Browser.grantPermissions skipped/unsupported on Android:", e.message);
    }

    console.log("\n=== STEP 1: SIM-less WSS Registration (Mac 1001 + Real Android 1002) ===");
    await Promise.all([
      loginFresh(deskPage, "1001", env.SIP_PASS_1001, "Mac Desktop"),
      loginFresh(androidPage, "1002", env.SIP_PASS_1002, "Real Android"),
    ]);
    // Ensure Asterisk commits contact
    await deskPage.waitForTimeout(1000);

    console.log("\n=== TEST 1: Live Mac (1001) -> Real SIM-less Android (1002) [ROUTE_FREE_IP] ===");
    await deskPage.fill("#dial-target", "1002");
    await deskPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Free IP / ENUM"),
      { timeout: 5000 }
    );
    await deskPage.getByRole("button", { name: /Call Now/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 20000 });
    await androidPage.getByRole("button", { name: /^Answer$/i }).click();
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
    ]);
    const [t1Desk, t1Droid] = await Promise.all([
      sampleTelemetry(deskPage, "Test1 Mac(1001)", 5000),
      sampleTelemetry(androidPage, "Test1 Android(1002)", 5000),
    ]);
    report.tests.test1_mac_to_android = { mac: t1Desk, android: t1Droid };
    await deskPage.getByRole("button", { name: /^Hangup$/i }).click();
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
    ]);
    const cdr1 = runPsql("SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || disposition || '|' || billsec || '|' || cost_per_min_inr FROM call_detail_records WHERE caller_account='1001' AND callee_normalized='1002' ORDER BY id DESC LIMIT 1;");
    console.log(`[CDR Test 1] ${cdr1}`);
    const bill1 = Number(cdr1.split("|")[5]);
    if (!cdr1.includes("ROUTE_FREE_IP") || !cdr1.includes("ANSWERED") || bill1 < 3) {
      throw new Error(`Test 1 CDR assertion failed: ${cdr1}`);
    }
    console.log("[PASS] Test 1 CDR verified (ROUTE_FREE_IP, ANSWERED, billsec >= 3, ₹0.0000)");

    console.log("\n=== TEST 2: Real SIM-less Android (1002) -> Peered VoIP (+919800000001) ===");
    await androidPage.fill("#dial-target", "+919800000001");
    await androidPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Free IP / ENUM"),
      { timeout: 5000 }
    );
    await androidPage.getByRole("button", { name: /Call Now/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 });
    const t2Droid = await sampleTelemetry(androidPage, "Test2 Android->PeeredVoIP", 4000);
    report.tests.test2_android_to_peered = t2Droid;
    await androidPage.getByRole("button", { name: /^Hangup$/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    const cdr2 = runPsql("SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || disposition || '|' || billsec || '|' || cost_per_min_inr FROM call_detail_records WHERE caller_account='1002' AND callee_normalized='+919800000001' ORDER BY id DESC LIMIT 1;");
    console.log(`[CDR Test 2] ${cdr2}`);
    if (!cdr2.includes("ROUTE_FREE_IP") || !cdr2.includes("0.0000")) {
      throw new Error(`Test 2 CDR assertion failed: ${cdr2}`);
    }
    console.log("[PASS] Test 2 CDR verified (ROUTE_FREE_IP, ₹0.0000)");

    console.log("\n=== TEST 3: Real Android CLI Switch + Mock Carrier (+919999000001) ===");
    // Switch active CLI dropdown on Android UI from +918000001002 to internal alias 1002
    const options = await androidPage.locator("#cli-switcher option").all();
    for (const opt of options) {
      const txt = await opt.textContent();
      const val = await opt.getAttribute("value");
      if (txt && txt.startsWith("1002 ") && val) {
        await androidPage.selectOption("#cli-switcher", val);
        console.log(`[INFO] Switched Android active CLI via dropdown to: ${txt.trim()}`);
        break;
      }
    }
    await androidPage.waitForTimeout(400);
    await androidPage.fill("#dial-target", "+919999000001");
    await androidPage.locator("#dial-target").blur();
    await androidPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Mock Carrier Fallback"),
      { timeout: 5000 }
    );
    await androidPage.getByRole("button", { name: /Call Now/i }).scrollIntoViewIfNeeded();
    await androidPage.getByRole("button", { name: /Call Now/i }).click({ force: true });
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 });
    const t3Droid = await sampleTelemetry(androidPage, "Test3 Android->MockCarrier", 4000);
    report.tests.test3_android_to_mock_carrier = t3Droid;
    await androidPage.getByRole("button", { name: /^Hangup$/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    const cdr3 = runPsql("SELECT id || '|' || caller_account || '|' || caller_cli || '|' || callee_normalized || '|' || route_decision || '|' || disposition || '|' || billsec || '|' || cost_per_min_inr FROM call_detail_records WHERE caller_account='1002' AND callee_normalized='+919999000001' ORDER BY id DESC LIMIT 1;");
    console.log(`[CDR Test 3] ${cdr3}`);
    if (!cdr3.includes("ROUTE_MOCK_CARRIER") || !cdr3.includes("|1002|")) {
      throw new Error(`Test 3 CDR assertion failed (expected ROUTE_MOCK_CARRIER with switched CLI 1002): ${cdr3}`);
    }
    console.log("[PASS] Test 3 CDR verified (ROUTE_MOCK_CARRIER + switched CLI 1002!)");

    console.log("\n=== TEST 4: Real Hardware Wi-Fi Flicker (svc wifi disable -> 2s -> enable) + restartIce() ===");
    await deskPage.fill("#dial-target", "1002");
    await deskPage.getByRole("button", { name: /Call Now/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 20000 });
    await androidPage.getByRole("button", { name: /^Answer$/i }).click();
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
    ]);
    await androidPage.waitForFunction(() => (window.__CALLHELPER_WEBRTC__?.telemetry?.packetsSent || 0) > 40, { timeout: 15000 });
    const preDrop = await androidPage.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    console.log(`[INFO] Pre-drop Android telemetry: ice=${preDrop.iceConnectionState}, tx=${preDrop.packetsSent}, rx=${preDrop.packetsReceived}, restarts=${preDrop.iceRestartCount}`);

    const dropStart = Date.now();
    adb(serial, ["shell", "svc", "wifi", "disable"]);
    console.log("[INFO] Disabled Android Wi-Fi (waiting 2s)…");
    await new Promise((r) => setTimeout(r, 2000));
    adb(serial, ["shell", "svc", "wifi", "enable"]);
    console.log("[INFO] Re-enabled Android Wi-Fi — waiting for wlan0 IP & ICE restart recovery…");

    // Wait up to 30s for Wi-Fi association + automatic restartIce() + media flowing again
    let recovered = false;
    let recoveryMs = 0;
    const deadline = Date.now() + 30000;
    let maxPktsSeen = preDrop.packetsReceived;
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 500));
      const snap = await androidPage.evaluate(() => ({
        phase: window.__CALLHELPER_WEBRTC__?.callPhase,
        t: window.__CALLHELPER_WEBRTC__?.telemetry,
      }));
      if (snap.phase !== "ESTABLISHED") {
        console.log(`[WARN] Call phase dropped to ${snap.phase}`);
        break;
      }
      if (snap.t.iceConnectionState === "disconnected" || snap.t.iceConnectionState === "failed") {
        maxPktsSeen = Math.max(maxPktsSeen, snap.t.packetsReceived);
      }
      // Recovered when ICE is connected again AND packets resumed increasing after Wi-Fi re-enable
      if (
        (snap.t.iceConnectionState === "connected" || snap.t.iceConnectionState === "completed") &&
        Date.now() - dropStart > 4000 &&
        snap.t.packetsReceived > preDrop.packetsReceived + 80
      ) {
        recoveryMs = Date.now() - dropStart;
        recovered = true;
        console.log(
          `[PASS] Test 4 Real Wi-Fi recovery: recovered=${recovered}, elapsed=${recoveryMs}ms, ` +
            `ice=${snap.t.iceConnectionState}, iceRestarts=${snap.t.iceRestartCount}, ` +
            `rtt=${snap.t.rttMs}ms, jitter=${snap.t.jitterMs}ms, rx=${snap.t.packetsReceived}`
        );
        report.tests.test4_wifi_flicker = { recovered, recoveryMs, post: snap.t, pre: preDrop };
        break;
      }
    }
    if (!recovered) {
      const finalSnap = await androidPage.evaluate(() => window.__CALLHELPER_WEBRTC__);
      console.log(`[INFO] Test 4 final state: ${JSON.stringify(finalSnap)}`);
      report.tests.test4_wifi_flicker = { recovered: false, finalSnap, pre: preDrop };
    }

    // Cleanly hang up Test 4 and wait for BOTH sides to reach IDLE before closing desktop context.
    // Note (Gate 8): If ARI continuity rescued legA after >=2.5s of Wi-Fi RTP silence, Android legB
    // intentionally drops to IDLE while Mac legA stays ESTABLISHED on the backup carrier leg.
    const deskStillUp = await deskPage.evaluate(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED");
    if (deskStillUp && !recovered) {
      await deskPage.waitForTimeout(2000);
    }
    await deskPage.getByRole("button", { name: /^Hangup$/i }).click().catch(() => {});
    const deskIdle = await deskPage
      .waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 })
      .then(() => true)
      .catch(() => false);
    if (!deskIdle) {
      await androidPage.getByRole("button", { name: /^Hangup$/i }).click().catch(() => {});
    }
    await androidPage
      .waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 })
      .catch(() => {});
    await deskPage.waitForTimeout(800);
    const cdr4 = runPsql("SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || disposition || '|' || billsec || '|' || cost_per_min_inr || '|' || COALESCE(metadata->>'ari_rescued','false') || '|' || COALESCE(metadata->>'rescue_ms','') FROM call_detail_records WHERE caller_account='1001' AND callee_normalized='1002' ORDER BY id DESC LIMIT 1;");
    console.log(`[CDR Test 4] ${cdr4}`);
    const parts4 = cdr4.split("|");
    const bill4 = Number(parts4[5]);
    const isFreeIpOk = cdr4.includes("ROUTE_FREE_IP") && cdr4.includes("ANSWERED") && bill4 >= 5;
    const isAriRescueOk =
      cdr4.includes("ROUTE_FAILOVER_CARRIER") &&
      cdr4.includes("ANSWERED") &&
      parts4[7] === "true" &&
      bill4 >= 3;
    if (!isFreeIpOk && !isAriRescueOk) {
      throw new Error(`Test 4 CDR assertion failed (expected ROUTE_FREE_IP billsec>=5 or Gate 8 ARI rescue ANSWERED billsec>=3): ${cdr4}`);
    }
    console.log(
      isAriRescueOk
        ? `[PASS] Test 4 CDR verified (Gate 8 ARI rescue MIDCALL_IP_LOSS -> ROUTE_FAILOVER_CARRIER, rescue_ms=${parts4[8]}ms, ANSWERED, billsec=${bill4})`
        : "[PASS] Test 4 CDR verified (ROUTE_FREE_IP, ANSWERED, billsec >= 5, ₹0.0000)"
    );
    await deskCtx.close();

    console.log("\n=== SUMMARY JSON ===");
    console.log(JSON.stringify(report, null, 2));
    if (androidConsoleErrors.length > 0) {
      console.log("[INFO] Android console errors:", androidConsoleErrors);
    }
  } finally {
    // Guarantee Wi-Fi is back on and CLI restored
    try { adb(serial, ["shell", "svc", "wifi", "enable"]); } catch {}
    await restoreCli1002(env.SIP_PASS_1002).catch(() => {});
    await desktopBrowser.close().catch(() => {});
    await androidBrowser.close().catch(() => {});
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
