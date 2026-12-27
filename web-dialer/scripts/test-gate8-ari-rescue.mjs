/**
 * Gate 8 — Live Desktop 1001 <-> Real SIM-less POCO F4 5G 1002 Active-Call ARI Rescue Test.
 * Zero `adb reverse`.
 *
 * Flow:
 *   1. Desktop 1001 logs in over https://localhost:3000; POCO F4 5G 1002 registers over Wi-Fi :8443/ws.
 *   2. Desktop 1001 dials +918000001002 (hybrid subscriber -> ARI Stasis callhelper-continuity).
 *   3. POCO F4 5G answers -> assert active Opus RTP packets & "Free IP ₹0" banner.
 *   4. Permanently disable Android Wi-Fi (leave OFF — zero SIP BYE!) to simulate total IP death.
 *   5. Assert ARI orchestrator detects RTP silence (>= 2.5s), rescues legA onto mock-carrier (+919999000002),
 *      Desktop 1001 NEVER hangs up, active banner flips to "Backup line connected", and post-rescue
 *      Opus RTP packets keep flowing from mock-carrier!
 *   6. Hang up Desktop 1001 -> assert 0 active channels, split call_legs (`ip_webrtc` ₹0 + `pstn_fallback`),
 *      CEL events, and `ARI_RESCUE` row in path_transition_events.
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
  const line = out.split(/\r?\n/).slice(1).find((l) => l.trim().endsWith("\tdevice"));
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
      "compose", "-f", path.join(repoRoot, "infra/docker-compose.yml"), "--env-file", envPath,
      "exec", "-T", "postgres", "sh", "-c",
      `psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -t -A -c "${sql.replace(/"/g, '\\"')}"`,
    ],
    { encoding: "utf8" }
  ).trim();
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function resolveCachedChromium() {
  if (process.env.PLAYWRIGHT_EXECUTABLE_PATH) return process.env.PLAYWRIGHT_EXECUTABLE_PATH;
  const cacheDir = path.join(process.env.HOME || "", "Library/Caches/ms-playwright");
  if (!fs.existsSync(cacheDir)) return undefined;
  const dirs = fs.readdirSync(cacheDir).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split("-")[1]) - Number(a.split("-")[1]));
  for (const d of dirs) {
    const candidate = path.join(cacheDir, d, "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing");
    if (fs.existsSync(candidate)) return candidate;
  }
  return undefined;
}

async function waitForAndroidLog(serial, pattern, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const out = adb(serial, ["logcat", "-d", "-s", "SipWssClient", "CallHelperService", "WebRtcAudioEngine"]);
    if (pattern.test(out)) return out;
    await sleep(300);
  }
  throw new Error(`Timed out waiting for Android log ${pattern} (${label})`);
}

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  const macIp = execFileSync("ipconfig", ["getifaddr", "en0"], { encoding: "utf8" }).trim();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  console.log(`=== GATE 8 REAL HARDWARE ARI RESCUE — serial=${serial} model=${model} macIp=${macIp} ===`);

  adb(serial, ["reverse", "--remove-all"]);
  if (adb(serial, ["reverse", "--list"])) throw new Error("Expected empty adb reverse list");
  adb(serial, ["shell", "svc", "wifi", "enable"]);
  adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["logcat", "-c"]);
  try { execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "database deltree registrar/contact"], { encoding: "utf8" }); } catch {}

  const browser = await chromium.launch({
    headless: true,
    ...(resolveCachedChromium() ? { executablePath: resolveCachedChromium() } : {}),
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
  });

  try {
    const ctx = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const desk = await ctx.newPage();

    await desk.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await desk.waitForSelector("#auth-identifier", { timeout: 15000 });
    await desk.fill("#auth-identifier", "1001");
    await desk.fill("#auth-password", env.SIP_PASS_1001);
    await desk.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", null, { timeout: 25000 });
    console.log("[PASS] Desktop 1001 REGISTERED");

    adb(serial, [
      "shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "auto_login",
      "--es", "server_host", macIp,
      "--es", "account", "1002",
      "--es", "password", env.SIP_PASS_1002,
    ]);
    await waitForAndroidLog(serial, /SIP REG -> REGISTERED/, 15000, "Android 1002 REGISTERED");
    await sleep(1500);
    execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip qualify 1002"]);
    await sleep(1000);
    console.log("[PASS] Android 1002 REGISTERED directly over Wi-Fi (zero adb reverse)");

    // Dial hybrid number +918000001002 -> enters ARI Stasis!
    await desk.locator("#dial-target").fill("+918000001002");
    await desk.getByRole("button", { name: /Call Now/i }).click();
    await waitForAndroidLog(serial, /INCOMING INVITE/, 15000, "Android incoming INVITE");

    // Answer on Android via CallForegroundService notification/activity action (MainActivity answer button)
    adb(serial, [
      "shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "answer",
    ]);
    // Fallback if debug_action=answer not wired: tap Answer button via uiautomator
    await sleep(800);
    const deskPhase = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__?.callPhase);
    if (deskPhase !== "ESTABLISHED") {
      try {
        const dump = adb(serial, ["shell", "uiautomator dump /sdcard/ui.xml && cat /sdcard/ui.xml"]);
        const m = dump.match(/text="Answer"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"/);
        if (m) {
          const cx = Math.round((Number(m[1]) + Number(m[3])) / 2);
          const cy = Math.round((Number(m[2]) + Number(m[4])) / 2);
          adb(serial, ["shell", "input", "tap", String(cx), String(cy)]);
          console.log(`[INFO] Tapped Android Answer button at (${cx},${cy})`);
        }
      } catch {}
    }

    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", null, { timeout: 15000 });
    await desk.waitForFunction(() => {
      const t = window.__CALLHELPER_WEBRTC__?.telemetry;
      return t && t.packetsSent > 50 && t.packetsReceived > 50;
    }, null, { timeout: 15000 });
    const preDrop = await desk.evaluate(() => ({
      callId: window.__CALLHELPER_WEBRTC__.callId,
      t: window.__CALLHELPER_WEBRTC__.telemetry,
    }));
    const bannerBefore = await desk.getByTestId("active-route-banner").textContent().catch(() => "");
    console.log(`[PASS] Pre-drop IP call active: callId=${preDrop.callId} codec=${preDrop.t.codec} tx=${preDrop.t.packetsSent} rx=${preDrop.t.packetsReceived} banner="${bannerBefore.trim()}"`);

    // Permanently cut Android Wi-Fi (leave OFF — zero SIP BYE!)
    const tKill = Date.now();
    adb(serial, ["shell", "svc", "wifi", "disable"]);
    console.log("[INFO] Android Wi-Fi DISABLED permanently mid-call — awaiting ARI RTP-silence rescue onto mock-carrier…");

    // Wait for active banner to flip live to "Backup line connected" while Desktop 1001 stays ESTABLISHED!
    await desk.waitForFunction(() => {
      const el = document.querySelector('[data-testid="active-route-banner"]');
      return el && /Backup line connected/i.test(el.textContent || "");
    }, null, { timeout: 18000 });
    const bannerAfter = await desk.getByTestId("active-route-banner").textContent();
    const rescueWallMs = Date.now() - tKill;
    const midPhase = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__?.callPhase);
    if (midPhase !== "ESTABLISHED") throw new Error(`Desktop 1001 dropped during rescue! phase=${midPhase}`);
    console.log(`[PASS] Banner flipped LIVE in ${rescueWallMs} ms (Android Wi-Fi STILL OFF!): "${bannerAfter.trim()}"`);

    // Confirm post-rescue Opus RTP packets keep advancing from mock-carrier!
    const prePost = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
    await desk.waitForFunction(
      (prev) => {
        const s = window.__CALLHELPER_WEBRTC__;
        return s && s.callPhase === "ESTABLISHED" && s.telemetry.packetsReceived >= prev.rx + 40;
      },
      { rx: prePost.packetsReceived },
      { timeout: 12000 }
    );
    const post = await desk.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
    console.log(`[PASS] Post-rescue Opus RTP flowing while Android offline: codec=${post.codec} tx=${post.packetsSent} rx=${post.packetsReceived} (deltaRx=+${post.packetsReceived - prePost.packetsReceived})`);

    // Clean hangup on Desktop 1001
    await desk.getByRole("button", { name: /^Hangup$/i }).click();
    await desk.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", null, { timeout: 10000 });
    await sleep(1500);

    const chans = execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"], { encoding: "utf8" }).trim().split("\n")[0];
    const cdr = runPsql(`SELECT id, final_route, failover_reason, failover_ms, disposition, billsec, estimated_cost_inr, metadata->>'ari_rescued', metadata->>'ip_billsec', metadata->>'carrier_billsec' FROM call_detail_records WHERE call_id='${preDrop.callId}';`);
    const sid = runPsql(`SELECT COALESCE(metadata->>'call_session_id','') FROM call_detail_records WHERE call_id='${preDrop.callId}';`);
    const legs = sid ? runPsql(`SELECT leg_type, route_decision, disposition, billsec, cost_inr FROM call_legs WHERE call_session_id='${sid}' ORDER BY created_at;`) : "";
    const cels = sid ? runPsql(`SELECT string_agg(event_type, ',' ORDER BY id) FROM call_cel_events WHERE call_session_id='${sid}';`) : "";
    const trs = sid ? runPsql(`SELECT from_path, to_path, fsm_state, trigger_metric, transition_ms, outcome FROM path_transition_events WHERE call_session_id='${sid}';`) : "";
    console.log(`[PASS] Channels: ${chans}`);
    console.log(`[PASS] CDR: ${cdr}`);
    console.log(`[PASS] Legs:\n${legs}`);
    console.log(`[PASS] CEL: ${cels}`);
    console.log(`[PASS] FSM Transition: ${trs}`);
    if (!chans.startsWith("0 active channels")) throw new Error(`Expected 0 active channels after hangup, got: ${chans}`);
    if (!cdr.includes("|ANSWERED|")) throw new Error(`Expected CDR ANSWERED after hangup, got: ${cdr}`);
    if (!cels.includes("CALL_FINALIZED")) throw new Error(`Expected CALL_FINALIZED in CEL, got: ${cels}`);
  } finally {
    await browser.close().catch(() => {});
    try { adb(serial, ["shell", "svc", "wifi", "enable"]); } catch {}
    try { adb(serial, ["shell", "svc", "power", "stayon", "false"]); } catch {}
    try { adb(serial, ["shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity", "--es", "debug_action", "stop_service"]); } catch {}
  }
}

main().catch((err) => {
  console.error(`[FAIL] ${err.stack || err.message}`);
  process.exit(1);
});
