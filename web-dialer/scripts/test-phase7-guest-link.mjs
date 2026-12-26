/**
 * Call_Helper Phase 7 — Live Zero-Install 1-Tap Guest WebRTC Call Link Test.
 *
 * Proves:
 *   1. Authenticated Mac caller (1001) clicks "Create 1-Tap Free Call Link" in Dialer UI.
 *   2. Completely logged-out real SIM-less Android Chrome opens /c/<token> (clean context/storage).
 *   3. Android taps "Answer Call" -> registers ephemeral guest_<shortid> over WSS -> rings Mac 1001.
 *   4. Mac answers -> live two-way audio/opus RTP (> 100 packets tx & rx on BOTH sides, ICE connected).
 *   5. Hangup -> CDR logs ROUTE_GUEST_WEB_IP, ANSWERED, billsec >= 3, cost_per_min_inr=0.0000.
 *   6. Re-opening /c/<token> returns HTTP 410 Gone and renders "This one-time call link has expired."
 *   7. Ephemeral guest_* rows are purged from ps_endpoints, ps_auths, and ps_aors.
 *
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

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const androidVer = adb(serial, ["shell", "getprop", "ro.build.version.release"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["shell", "wm", "dismiss-keyguard"]);
  console.log(`=== PHASE 7 GUEST LINK TEST — HARDWARE: serial=${serial}, model=${model}, Android=${androidVer}, sim=${simState} ===`);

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

    // Logged-out Android guest tab (clean storage, zero app JWT/login)
    const androidCtx = androidBrowser.contexts()[0];
    const guestPage = await androidCtx.newPage();
    await guestPage.bringToFront().catch(() => {});
    const guestConsoleErrs = [];
    guestPage.on("console", (m) => {
      if (m.type() === "error") guestConsoleErrs.push(m.text());
    });
    const cdp = await androidCtx.newCDPSession(guestPage);
    await cdp.send("Security.enable");
    await cdp.send("Security.setIgnoreCertificateErrors", { ignore: true });
    try {
      await cdp.send("Browser.grantPermissions", { permissions: ["audioCapture"], origin: BASE_URL });
    } catch {}

    // 1. Authenticated Mac caller (1001) logs in and clicks "Create 1-Tap Free Call Link"
    await deskPage.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await deskPage.evaluate(() => window.localStorage.clear());
    await deskPage.reload({ waitUntil: "domcontentloaded" });
    await deskPage.waitForSelector("#auth-identifier", { timeout: 15000 });
    await deskPage.fill("#auth-identifier", "1001");
    await deskPage.fill("#auth-password", env.SIP_PASS_1001);
    await deskPage.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
    await deskPage.waitForFunction(
      () => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
      { timeout: 25000 }
    );
    console.log("[PASS] Mac Caller (1001) REGISTERED");

    await deskPage.getByTestId("create-guest-link-btn").click();
    await deskPage.waitForSelector('[data-testid="guest-link-url"]', { timeout: 10000 });
    const guestUrl = await deskPage.inputValue('[data-testid="guest-link-url"]');
    const token = guestUrl.split("/c/")[1];
    if (!token) throw new Error(`Invalid guest link URL: ${guestUrl}`);
    console.log(`[PASS] Mac generated 1-tap guest link: ${guestUrl}`);

    const guestSipUser = runPsql(`SELECT guest_sip_user FROM guest_call_links WHERE token = '${token}';`);
    console.log(`[INFO] Provisioned ephemeral Realtime user: ${guestSipUser}`);

    // 2. Logged-out real Android Chrome navigates to /c/<token> (zero login wall!)
    await guestPage.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await guestPage.evaluate(() => window.localStorage.clear());
    const tOpen = Date.now();
    await guestPage.goto(guestUrl, { waitUntil: "domcontentloaded" });
    await guestPage.waitForSelector('[data-testid="guest-answer-btn"]', { timeout: 15000 });
    const bodyText = await guestPage.innerText("main");
    if (!/incoming free voice call from/i.test(bodyText) || !bodyText.includes("+918000001001")) {
      throw new Error(`Unexpected guest page text: ${bodyText}`);
    }
    console.log(`[PASS] Logged-out Android loaded /c/<token> in ${Date.now() - tOpen} ms (zero login wall)`);

    // 3. One-tap Answer Call -> connects WSS guest_* -> rings Mac 1001 -> Mac answers
    const tTap = Date.now();
    await guestPage.getByTestId("guest-answer-btn").scrollIntoViewIfNeeded().catch(() => {});
    await guestPage.getByTestId("guest-answer-btn").click({ force: true });
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 20000 });
    await deskPage.getByRole("button", { name: /^Answer$/i }).click();
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
      guestPage.waitForFunction(() => window.__CALLHELPER_GUEST__?.phase === "ESTABLISHED", { timeout: 20000 }),
    ]);
    const connectMs = Date.now() - tTap;
    console.log(`[PASS] Guest call CONNECTED (1-tap -> ESTABLISHED) in ${connectMs} ms`);

    // Wait until both sides hit ICE connected and stream Opus packets for 5 seconds
    await Promise.all([
      deskPage.waitForFunction(
        () => {
          const t = window.__CALLHELPER_WEBRTC__?.telemetry;
          return t && (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") && t.packetsSent > 0 && t.packetsReceived > 0;
        },
        { timeout: 15000 }
      ),
      guestPage.waitForFunction(
        () => {
          const t = window.__CALLHELPER_GUEST__?.telemetry;
          return t && (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") && t.packetsSent > 0 && t.packetsReceived > 0;
        },
        { timeout: 15000 }
      ),
    ]);
    await new Promise((r) => setTimeout(r, 5000));
    const macStats = await deskPage.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    const guestStats = await guestPage.evaluate(() => ({ ...window.__CALLHELPER_GUEST__.telemetry }));
    console.log(
      `[INFO] Mac(1001) stats: ice=${macStats.iceConnectionState}, codec=${macStats.codec}, rtt=${macStats.rttMs}ms, loss=${macStats.packetLossPct}%, tx=${macStats.packetsSent}pkts/${macStats.bytesSent}B, rx=${macStats.packetsReceived}pkts/${macStats.bytesReceived}B`
    );
    console.log(
      `[INFO] Android Guest(${guestSipUser}) stats: ice=${guestStats.iceConnectionState}, codec=${guestStats.codec}, rtt=${guestStats.rttMs}ms, loss=${guestStats.packetLossPct}%, tx=${guestStats.packetsSent}pkts/${guestStats.bytesSent}B, rx=${guestStats.packetsReceived}pkts/${guestStats.bytesReceived}B`
    );
    if (
      macStats.packetsSent <= 100 ||
      macStats.packetsReceived <= 100 ||
      guestStats.packetsSent <= 100 ||
      guestStats.packetsReceived <= 100
    ) {
      throw new Error(`Insufficient Opus RTP packets: mac=${JSON.stringify(macStats)} guest=${JSON.stringify(guestStats)}`);
    }
    console.log("[PASS] Bidirectional Opus RTP > 100 packets verified on BOTH Mac & logged-out Android!");

    // 4. Hangup cleanly and wait for CDR finalization + cleanup
    await guestPage.getByTestId("guest-hangup-btn").click({ force: true });
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      guestPage.waitForFunction(() => window.__CALLHELPER_GUEST__?.phase === "EXPIRED", { timeout: 10000 }),
    ]);
    await deskPage.waitForTimeout(800);

    const cdr = runPsql(
      `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || disposition || '|' || billsec || '|' || cost_per_min_inr || '|' || estimated_cost_inr FROM call_detail_records WHERE caller_account='${guestSipUser}' ORDER BY id DESC LIMIT 1;`
    );
    console.log(`[CDR Phase 7] ${cdr}`);
    const parts = cdr.split("|");
    if (
      parts[3] !== "ROUTE_GUEST_WEB_IP" ||
      parts[4] !== "ANSWERED" ||
      Number(parts[5]) < 3 ||
      Number(parts[6]) !== 0
    ) {
      throw new Error(`Phase 7 CDR assertion failed: ${cdr}`);
    }
    console.log("[PASS] CDR verified (ROUTE_GUEST_WEB_IP, ANSWERED, billsec >= 3, ₹0.0000)");

    // 5. Re-open /c/<token> -> HTTP 410 Gone from API & expired screen in browser
    const apiCheck = await fetch(`${API_URL}/api/v1/guest-links/${token}`);
    console.log(`[INFO] Re-check GET /api/v1/guest-links/${token} -> HTTP ${apiCheck.status}`);
    if (apiCheck.status !== 410) throw new Error(`Expected 410 Gone, got ${apiCheck.status}`);

    await guestPage.reload({ waitUntil: "domcontentloaded" });
    await guestPage.waitForSelector('[data-testid="guest-expired"]', { timeout: 10000 });
    const expiredText = await guestPage.innerText('[data-testid="guest-expired"]');
    if (!expiredText.includes("This one-time call link has expired.")) {
      throw new Error(`Unexpected expired UI text: ${expiredText}`);
    }
    console.log("[PASS] Re-opening /c/<token> shows HTTP 410 & expired screen");

    // 6. Verify ephemeral guest_* account was deleted from ALL PJSIP Realtime tables
    const epCount = Number(runPsql(`SELECT COUNT(*) FROM ps_endpoints WHERE id = '${guestSipUser}';`));
    const authCount = Number(runPsql(`SELECT COUNT(*) FROM ps_auths WHERE id = '${guestSipUser}';`));
    const aorCount = Number(runPsql(`SELECT COUNT(*) FROM ps_aors WHERE id = '${guestSipUser}';`));
    const linkStatus = runPsql(`SELECT status FROM guest_call_links WHERE token = '${token}';`);
    console.log(`[INFO] Cleanup check: link_status=${linkStatus}, ps_endpoints=${epCount}, ps_auths=${authCount}, ps_aors=${aorCount}`);
    if (epCount !== 0 || authCount !== 0 || aorCount !== 0 || linkStatus !== "COMPLETED") {
      throw new Error(`Cleanup failed: status=${linkStatus} ep=${epCount} auth=${authCount} aor=${aorCount}`);
    }
    console.log("[PASS] Ephemeral guest_* PJSIP Realtime rows completely purged!");

    if (guestConsoleErrs.length > 0) {
      console.log("[INFO] Guest console errors:", guestConsoleErrs);
    }

    await guestPage.close().catch(() => {});
    await deskCtx.close();
  } finally {
    try { adb(serial, ["shell", "svc", "power", "stayon", "false"]); } catch {}
    await desktopBrowser.close().catch(() => {});
    await androidBrowser.close().catch(() => {});
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
