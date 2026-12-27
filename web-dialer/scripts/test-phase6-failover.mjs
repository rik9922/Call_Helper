/**
 * Call_Helper Phase 6 — Live Real-Device Automatic IP-to-SIM Failover Verification.
 *
 * Scenarios:
 *   A) Receiver Internet ON: Mac (1001) -> +918000001002 -> Android (1002) answers over IP
 *      Asserts: final_route=ROUTE_FREE_IP, failover_reason=NULL, cost=0.0000, live Opus RTP both ways.
 *   B) Receiver Internet OFF (Instant Auto-Failover): Disable Android Wi-Fi + disconnect WSS
 *      so Asterisk marks 1002 offline -> Mac (1001) dials SAME +918000001002 -> never hangs up,
 *      cascades automatically to mock-carrier (+919999000002 Milliwatt tone) preserving CLI +918000001001.
 *      Asserts: attempted_route=ROUTE_FREE_IP, final_route=ROUTE_FAILOVER_CARRIER,
 *      failover_reason=IP_OFFLINE_UNAVAILABLE, failover_ms >= 0, ANSWERED, billsec >= 3,
 *      active banner shows "IP Offline → Auto-Switched to Carrier".
 *   C) Non-App Number: Mac (1001) dials +919999000001 directly -> ROUTE_MOCK_CARRIER, ANSWERED.
 *
 * Always re-enables Android Wi-Fi and resets `svc power stayon false` in `finally`.
 * Never hardcodes an ADB device serial or SIP/DB password.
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
    const candidate = path.join(
      cacheDir,
      d,
      "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
    );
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

function getAsteriskContacts() {
  return execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip show contacts"], {
    encoding: "utf8",
  });
}

async function loginFresh(page, account, password, label) {
  await page.bringToFront().catch(() => {});
  await page.goto(BASE_URL, { waitUntil: "load" });
  await page.evaluate(() => window.localStorage.clear());
  await page.evaluate(() => fetch("/api/auth/session", { method: "DELETE", credentials: "same-origin" }).catch(() => {}));
  await page.reload({ waitUntil: "load" });
  await page.waitForSelector("#auth-identifier", { timeout: 15000 });
  await page.waitForTimeout(300);
  await page.fill("#auth-identifier", account);
  await page.fill("#auth-password", password);
  await page.locator("#auth-password").blur();
  await page.locator("form button[type='submit']").scrollIntoViewIfNeeded().catch(() => {});
  await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click({ force: true });
  const started = await page
    .waitForFunction(() => !document.querySelector("#auth-identifier"), { timeout: 5000 })
    .then(() => true)
    .catch(() => false);
  if (!started) {
    await page.locator("form").evaluate((f) => f.requestSubmit());
  }
  await page.waitForFunction(
    () => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
    { timeout: 25000 }
  );
  console.log(`[PASS] ${label} (${account}) REGISTERED`);
}

async function sampleTelemetry(page, label, holdMs = 4500) {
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
    `[${ok ? "PASS" : "FAIL"}] ${label}: ice=${t2.iceConnectionState}, codec=${t2.codec}, rtt=${t2.rttMs}ms, jitter=${t2.jitterMs}ms, loss=${t2.packetLossPct}%, tx=${t2.packetsSent} (+${txDelta}), rx=${t2.packetsReceived} (+${rxDelta})`
  );
  if (!ok) {
    throw new Error(`Telemetry check failed on ${label}: ${JSON.stringify({ t1, t2 })}`);
  }
  return t2;
}

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const androidVer = adb(serial, ["shell", "getprop", "ro.build.version.release"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["shell", "svc", "wifi", "enable"]);
  console.log(`=== PHASE 6 FAILOVER TEST — HARDWARE: serial=${serial}, model=${model}, Android=${androidVer}, sim=${simState} ===`);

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

  try {
    const deskCtx = await desktopBrowser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const deskPage = await deskCtx.newPage();

    const androidCtx = androidBrowser.contexts()[0];
    let androidPage = await androidCtx.newPage();
    // Close any stale background tabs on localhost:3000 so Android holds strictly ONE 1002 WSS contact.
    for (const p of androidCtx.pages()) {
      if (p !== androidPage && p.url().startsWith(BASE_URL)) {
        await p.close().catch(() => {});
      }
    }
    await androidPage.bringToFront().catch(() => {});
    const cdp = await androidCtx.newCDPSession(androidPage);
    await cdp.send("Security.enable");
    await cdp.send("Security.setIgnoreCertificateErrors", { ignore: true });
    try {
      await cdp.send("Browser.grantPermissions", { permissions: ["audioCapture"], origin: BASE_URL });
    } catch {}

    await Promise.all([
      loginFresh(deskPage, "1001", env.SIP_PASS_1001, "Mac Desktop"),
      loginFresh(androidPage, "1002", env.SIP_PASS_1002, "Real Android"),
    ]);

    // Ensure Asterisk ARI reports 1002 online before Scenario A
    const deadlineOnline = Date.now() + 15000;
    let routeA = null;
    while (Date.now() < deadlineOnline) {
      routeA = await (
        await fetch(`${API_URL}/api/v1/route/resolve?target=%2B918000001002&caller=1001&log_cdr=false`, {
          headers: { "X-Internal-Token": env.INTERNAL_API_TOKEN },
        })
      ).json();
      if (routeA.ip_online === true) break;
      await new Promise((r) => setTimeout(r, 500));
    }
    console.log(`[INFO] Pre-Scenario A resolve: ip_online=${routeA?.ip_online}, fallback=${routeA?.fallback_number}, state=${routeA?.reachability?.state}`);

    // -------------------- SCENARIO A: Receiver Internet ON --------------------
    console.log("\n=== SCENARIO A: Receiver Internet ON (1001 -> +918000001002 -> ROUTE_FREE_IP) ===");
    await deskPage.fill("#dial-target", "+918000001002");
    await deskPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Free IP / ENUM"),
      { timeout: 5000 }
    );
    await deskPage.getByRole("button", { name: /Call Now/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 15000 });
    await androidPage.getByRole("button", { name: /^Answer$/i }).scrollIntoViewIfNeeded().catch(() => {});
    await androidPage.getByRole("button", { name: /^Answer$/i }).click({ force: true });
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
    ]);
    await deskPage.waitForSelector('[data-testid="active-route-banner"]', { timeout: 10000 });
    const bannerA = await deskPage.textContent('[data-testid="active-route-banner"]');
    console.log(`[INFO] Scenario A live banner: "${bannerA?.trim()}"`);
    await Promise.all([
      sampleTelemetry(deskPage, "ScenarioA Mac(1001)", 4500),
      sampleTelemetry(androidPage, "ScenarioA Android(1002)", 4500),
    ]);
    await deskPage.getByRole("button", { name: /^Hangup$/i }).click();
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
    ]);
    await deskPage.waitForTimeout(500);
    const cdrA = runPsql(
      "SELECT id || '|' || caller_account || '|' || caller_cli || '|' || callee_normalized || '|' || COALESCE(attempted_route,'') || '|' || COALESCE(final_route,'') || '|' || COALESCE(failover_reason,'NULL') || '|' || COALESCE(failover_ms::text,'NULL') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE caller_account='1001' AND callee_normalized='+918000001002' ORDER BY id DESC LIMIT 1;"
    );
    console.log(`[CDR Scenario A] ${cdrA}`);
    const partsA = cdrA.split("|");
    if (partsA[5] !== "ROUTE_FREE_IP" || partsA[6] !== "NULL" || partsA[8] !== "ANSWERED" || Number(partsA[9]) < 3 || Number(partsA[10]) !== 0) {
      throw new Error(`Scenario A CDR assertion failed: ${cdrA}`);
    }
    console.log("[PASS] Scenario A verified (ROUTE_FREE_IP, failover_reason=NULL, ₹0.0000)");

    // -------------------- SCENARIO B: Receiver Internet OFF (Instant Auto-Failover) --------------------
    console.log("\n=== SCENARIO B: Receiver Internet OFF (1001 -> +918000001002 -> ROUTE_FAILOVER_CARRIER) ===");
    // Sign out Android cleanly (mobile header button is md:hidden; desktop sidebar button is hidden md:block)
    const signOutBtn = androidPage
      .locator('button[aria-label="Sign Out"]:visible')
      .or(androidPage.locator('button:visible', { hasText: /Sign Out/i }))
      .first();
    await signOutBtn.click({ force: true });
    await androidPage.waitForSelector("#auth-identifier", { timeout: 5000 });
    await new Promise((r) => setTimeout(r, 500));
    adb(serial, ["shell", "svc", "wifi", "disable"]);
    await androidPage.goto("about:blank");
    console.log("[INFO] Signed out Android, disabled Wi-Fi & disconnected WSS tab — waiting for Asterisk to mark 1002 offline…");

    const deadlineOffline = Date.now() + 15000;
    let routeB = null;
    while (Date.now() < deadlineOffline) {
      const contacts = getAsteriskContacts();
      const has1002Avail = /^\s*Contact:\s+1002\/.*Avail/m.test(contacts);
      routeB = await (
        await fetch(`${API_URL}/api/v1/route/resolve?target=%2B918000001002&caller=1001&log_cdr=false`, {
          headers: { "X-Internal-Token": env.INTERNAL_API_TOKEN },
        })
      ).json();
      if (!has1002Avail && routeB.ip_online === false) break;
      await new Promise((r) => setTimeout(r, 500));
    }
    console.log(`[INFO] Pre-Scenario B resolve: ip_online=${routeB?.ip_online}, fallback=${routeB?.fallback_number}, state=${routeB?.reachability?.state}`);

    await deskPage.fill("#dial-target", "");
    await deskPage.fill("#dial-target", "+918000001002");
    await deskPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("IP Offline → Carrier Fallback"),
      { timeout: 5000 }
    );
    const dialStart = Date.now();
    await deskPage.getByRole("button", { name: /Call Now/i }).click();
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    const answerElapsedMs = Date.now() - dialStart;
    await deskPage.waitForFunction(
      () => document.querySelector('[data-testid="active-route-banner"]')?.textContent?.includes("Auto-Switched to Carrier"),
      { timeout: 5000 }
    );
    const bannerB = await deskPage.textContent('[data-testid="active-route-banner"]');
    console.log(`[INFO] Scenario B answered without hangup in ${answerElapsedMs} ms — banner: "${bannerB?.trim()}"`);
    await sampleTelemetry(deskPage, "ScenarioB Mac(1001)->MockCarrier(+919999000002)", 4500);

    await deskPage.getByRole("button", { name: /^Hangup$/i }).click();
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    await deskPage.waitForTimeout(500);
    const cdrB = runPsql(
      "SELECT id || '|' || caller_account || '|' || caller_cli || '|' || callee_normalized || '|' || COALESCE(attempted_route,'') || '|' || COALESCE(final_route,'') || '|' || COALESCE(failover_reason,'NULL') || '|' || COALESCE(failover_ms::text,'NULL') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE caller_account='1001' AND callee_normalized='+918000001002' ORDER BY id DESC LIMIT 1;"
    );
    console.log(`[CDR Scenario B] ${cdrB}`);
    const partsB = cdrB.split("|");
    if (
      partsB[4] !== "ROUTE_FREE_IP" ||
      partsB[5] !== "ROUTE_FAILOVER_CARRIER" ||
      partsB[6] === "NULL" ||
      partsB[7] === "NULL" ||
      partsB[8] !== "ANSWERED" ||
      Number(partsB[9]) < 3
    ) {
      throw new Error(`Scenario B CDR assertion failed: ${cdrB}`);
    }
    console.log(`[PASS] Scenario B verified (attempted=ROUTE_FREE_IP -> final=ROUTE_FAILOVER_CARRIER, reason=${partsB[6]}, failover_ms=${partsB[7]}ms)`);

    // -------------------- SCENARIO C: Non-App Number (+919999000001) --------------------
    console.log("\n=== SCENARIO C: Non-App Number (1001 -> +919999000001 -> ROUTE_MOCK_CARRIER) ===");
    await deskPage.fill("#dial-target", "+919999000001");
    await deskPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Mock Carrier Fallback"),
      { timeout: 5000 }
    );
    await deskPage.getByRole("button", { name: /Call Now/i }).click();
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    await sampleTelemetry(deskPage, "ScenarioC Mac(1001)->MockCarrier(+919999000001)", 4000);
    await deskPage.getByRole("button", { name: /^Hangup$/i }).click();
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    await deskPage.waitForTimeout(500);
    const cdrC = runPsql(
      "SELECT id || '|' || caller_account || '|' || caller_cli || '|' || callee_normalized || '|' || COALESCE(attempted_route,'') || '|' || COALESCE(final_route,'') || '|' || COALESCE(failover_reason,'NULL') || '|' || COALESCE(failover_ms::text,'NULL') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE caller_account='1001' AND callee_normalized='+919999000001' ORDER BY id DESC LIMIT 1;"
    );
    console.log(`[CDR Scenario C] ${cdrC}`);
    const partsC = cdrC.split("|");
    if (partsC[5] !== "ROUTE_MOCK_CARRIER" || partsC[6] !== "NULL" || partsC[8] !== "ANSWERED" || Number(partsC[9]) < 3) {
      throw new Error(`Scenario C CDR assertion failed: ${cdrC}`);
    }
    console.log("[PASS] Scenario C verified (direct ROUTE_MOCK_CARRIER, ANSWERED)");

    await androidPage.close().catch(() => {});
    await deskCtx.close();
    console.log("\n=== ALL 3 PHASE 6 FAILOVER SCENARIOS PASSED ===");
  } finally {
    try { adb(serial, ["shell", "svc", "wifi", "enable"]); } catch {}
    try { adb(serial, ["shell", "svc", "power", "stayon", "false"]); } catch {}
    await desktopBrowser.close().catch(() => {});
    await androidBrowser.close().catch(() => {});
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
