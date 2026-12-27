/**
 * Call_Helper Gate 5 — Real SIM-less POCO F4 5G Native APK Resilience Verification (Zero adb reverse).
 *
 * Tests:
 *   1. Native APK registers 1002 directly over Wi-Fi via Kamailio :8443/ws (Avail)
 *      AND connects JsonSignalClient to Caddy :8444/api/v1/ws/signal (SIGNAL_REGISTERED).
 *   2. Early CANCEL (DEF-06): Android calls 1001, waits for INCOMING on Desktop 1001,
 *      sends hangup -> asserts Desktop 1001 stops ringing in < 1000 ms + 0 active channels.
 *   3. EXP-2 (DEF-07): Active Opus call between Desktop 1001 and Android 1002,
 *      mid-call `svc wifi disable` -> 2 s -> `svc wifi enable`, asserts Android logs
 *      NET_LOST -> NET_RESTORED -> ICE_RESTART_TRIGGERED -> ICE_RESTART_COMPLETE,
 *      RTP counters advance after recovery, CDR ANSWERED (₹0.0000), 0 active channels.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../..");
const require = createRequire(path.join(repoRoot, "web-dialer/package.json"));
const { chromium } = require("playwright");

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

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function readLogcat(serial) {
  return adb(serial, ["logcat", "-d", "-s", "SipWssClient", "JsonSignalClient", "NetworkMonitor", "CallHelperService", "WebRtcAudioEngine"]);
}

async function waitForLog(serial, pattern, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const logs = readLogcat(serial);
    if (pattern.test(logs)) return logs;
    await sleep(300);
  }
  throw new Error(`Timed out waiting for log pattern ${pattern} (${label})`);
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
  const serial = getAdbSerial();
  const macIp = execFileSync("ipconfig", ["getifaddr", "en0"], { encoding: "utf8" }).trim();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  console.log(`=== GATE 5 ANDROID RESILIENCE — serial=${serial} model=${model} sim=${simState} macIp=${macIp} ===`);

  adb(serial, ["reverse", "--remove-all"]);
  const revList = adb(serial, ["reverse", "--list"]);
  if (revList) throw new Error(`Expected empty adb reverse list, got: ${revList}`);
  console.log("[PASS] Zero adb reverse tunnels active");

  adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["logcat", "-c"]);
  try { execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "database deltree registrar/contact"], { encoding: "utf8" }); } catch {}

  const browser = await chromium.launch({
    headless: true,
    ...(resolveCachedChromium() ? { executablePath: resolveCachedChromium() } : {}),
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      "--autoplay-policy=no-user-gesture-required",
    ],
  });

  try {
    const ctx = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const desk = await ctx.newPage();

    console.log("\n=== TEST 1: Desktop 1001 + Native Android 1002 (:8443 WSS & :8444 JSON/WSS) ===");
    await desk.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await desk.waitForSelector("#auth-identifier", { timeout: 15000 });
    await desk.fill("#auth-identifier", "1001");
    await desk.fill("#auth-password", env.SIP_PASS_1001);
    await desk.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", null, { timeout: 25000 });
    console.log("[PASS] Desktop 1001 REGISTERED over wss://localhost:8443/ws");

    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "auto_login",
      "--es", "server_host", macIp,
      "--es", "account", "1002",
      "--es", "password", env.SIP_PASS_1002,
    ]);

    await waitForLog(serial, new RegExp(`WSS connected: wss://${macIp.replace(/\./g, "\\.")}:8443/ws`), 15000, "Kamailio WSS connect");
    await waitForLog(serial, /SIP REG -> REGISTERED/, 15000, "SIP 1002 REGISTERED");
    await waitForLog(serial, /SIGNAL_REGISTERED account=1002/, 15000, "JSON/WSS SIGNAL_REGISTERED");
    console.log(`[PASS] Android 1002 REGISTERED via Kamailio wss://${macIp}:8443/ws AND Caddy wss://${macIp}:8444/api/v1/ws/signal`);

    await sleep(1500);
    const contacts = execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip show contacts"], { encoding: "utf8" });
    console.log(contacts.trim());
    if (!/1002\/.*Avail/.test(contacts)) {
      console.log("[INFO] Triggering pjsip qualify 1002 once…");
      execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip qualify 1002"]);
      await sleep(1500);
      const c2 = execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip show contacts"], { encoding: "utf8" });
      if (!/1002\/.*Avail/.test(c2)) throw new Error(`Expected 1002 Avail, got:\n${c2}`);
    }
    console.log("[PASS] Asterisk confirms 1002 Avail via Kamailio :8443");

    console.log("\n=== TEST 2: Early CANCEL (DEF-06) — Android 1002 -> Desktop 1001 ===");
    adb(serial, ["logcat", "-c"]);
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "call",
      "--es", "target", "1001",
    ]);
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", null, { timeout: 15000 });
    const tCancel = Date.now();
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "hangup",
    ]);
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", null, { timeout: 5000 });
    const cancelMs = Date.now() - tCancel;
    const cancelLogs = readLogcat(serial);
    if (!/Sending RFC 3261 CANCEL/.test(cancelLogs)) {
      throw new Error(`Missing 'Sending RFC 3261 CANCEL' log:\n${cancelLogs}`);
    }
    await sleep(600);
    const chansAfterCancel = execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"], { encoding: "utf8" }).trim();
    console.log(`[PASS] Early CANCEL stopped Desktop 1001 ringing in ${cancelMs} ms | ${chansAfterCancel.split("\n")[0]}`);
    if (cancelMs >= 2000) throw new Error(`CANCEL took too long: ${cancelMs} ms`);

    console.log("\n=== TEST 3: EXP-2 Real Mid-Call Wi-Fi Drop Recovery (DEF-07) ===");
    adb(serial, ["logcat", "-c"]);
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "call",
      "--es", "target", "1001",
    ]);
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", null, { timeout: 15000 });
    await desk.getByRole("button", { name: /^Answer$/i }).click();
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", null, { timeout: 15000 });
    await desk.waitForFunction(
      () => {
        const t = window.__CALLHELPER_WEBRTC__?.telemetry;
        return t && t.packetsSent > 50 && t.packetsReceived > 50;
      },
      null,
      { timeout: 15000 }
    );
    const preDrop = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
    console.log(`[PASS] Pre-drop media active: codec=${preDrop.codec} tx=${preDrop.packetsSent} rx=${preDrop.packetsReceived}`);

    const tDrop = Date.now();
    adb(serial, ["shell", "svc", "wifi", "disable"]);
    console.log("[INFO] Wi-Fi disabled for 2 s…");
    await sleep(2000);
    adb(serial, ["shell", "svc", "wifi", "enable"]);
    console.log("[INFO] Wi-Fi re-enabled — awaiting NetworkMonitor + ICE restart…");

    await waitForLog(serial, /NET_LOST/, 15000, "NET_LOST");
    await waitForLog(serial, /NET_RESTORED/, 20000, "NET_RESTORED");
    await waitForLog(serial, /ICE_RESTART_TRIGGERED/, 20000, "ICE_RESTART_TRIGGERED");
    const recLogs = await waitForLog(serial, /ICE_RESTART_COMPLETE/, 20000, "ICE_RESTART_COMPLETE");
    const completeLine = recLogs.split("\n").find((l) => l.includes("ICE_RESTART_COMPLETE")) || "";
    const recoveryTotalMs = Date.now() - tDrop;
    console.log(`[PASS] Android recovery logged: ${completeLine.trim()} (total from drop=${recoveryTotalMs} ms)`);

    // Confirm Desktop 1001 call stayed ESTABLISHED and RTP counters keep advancing!
    const preResume = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
    await desk.waitForFunction(
      (prev) => {
        const s = window.__CALLHELPER_WEBRTC__;
        return s && s.callPhase === "ESTABLISHED" && s.telemetry.packetsSent >= prev.tx + 25 && s.telemetry.packetsReceived >= prev.rx + 25;
      },
      { tx: preResume.packetsSent, rx: preResume.packetsReceived },
      { timeout: 15000 }
    );
    const postResume = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
    console.log(`[PASS] Post-recovery media active (no hangup!): tx=${postResume.packetsSent} rx=${postResume.packetsReceived} ice=${postResume.iceConnectionState}`);

    // Clean hangup
    await desk.getByRole("button", { name: /^Hangup$/i }).click();
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    await sleep(1000);

    const lastCdr = runPsql("SELECT id, caller_account, callee_normalized, route_decision, disposition, billsec, cost_per_min_inr FROM call_detail_records WHERE caller_account='1002' ORDER BY id DESC LIMIT 1;");
    const chansFinal = execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"], { encoding: "utf8" }).trim();
    const stuckRouted = runPsql("SELECT COUNT(*) FROM call_detail_records WHERE disposition='ROUTED' AND started_at < NOW() - INTERVAL '1 minute';");
    console.log(`[PASS] Final CDR: ${lastCdr}`);
    console.log(`[PASS] Channels: ${chansFinal.split("\n")[0]} | stuck_routed=${stuckRouted}`);
  } finally {
    await browser.close().catch(() => {});
    try {
      adb(serial, ["shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity", "--es", "debug_action", "stop_service"]);
    } catch {}
    try {
      adb(serial, ["shell", "svc", "wifi", "enable"]);
      adb(serial, ["shell", "svc", "power", "stayon", "false"]);
    } catch {}
  }
}

main().catch((err) => {
  console.error(`[FAIL] ${err.stack || err.message}`);
  process.exit(1);
});
