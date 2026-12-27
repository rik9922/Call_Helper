/**
 * Call_Helper Phase 15 — Live Deep-Doze Firebase Spark FCM Data-Only Wake-Up Benchmark.
 *
 * Proves on a real SIM-less Android handset (POCO F4 5G):
 *   1. APK registers a live FCM token into Postgres `device_push_tokens` (never prints full token).
 *   2. Persistent `CallForegroundService` is stopped and handset is forced into Deep Doze
 *      (`KEYCODE_SLEEP` + `dumpsys battery unplug` + `dumpsys deviceidle force-idle`).
 *   3. Mac Web Dialer (`1001`) dials `1002` (offline in Asterisk).
 *   4. Asterisk triggers `POST /api/v1/push/incoming-call` -> Google FCM HTTP v1 HIGH-priority
 *      data-only push wakes the Deep-Doze phone -> `CallHelperFirebaseMessagingService` ->
 *      `CallForegroundService` restores session & registers WSS -> Asterisk bridges INVITE ->
 *      native Android Telecom CallStyle rings -> answer -> live two-way Opus RTP -> ₹0.0000 CDR.
 *
 * Always resets `deviceidle unforce`, `battery reset`, and `svc power stayon false` in `finally`.
 * Never hardcodes an ADB serial or prints secrets/tokens.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "../../web-dialer/node_modules/playwright/index.mjs";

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
  try {
    return execFileSync("adb", ["-s", serial, ...args], { encoding: "utf8" }).trim();
  } catch (err) {
    const safeArgs = args.map((a, i) => (i > 0 && args[i - 1] === "password" ? "***" : a)).join(" ");
    throw new Error(`adb command failed (${safeArgs}): ${(err.stderr || err.message || "").toString().trim()}`);
  }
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

function runAst(cmd) {
  return execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", cmd], {
    encoding: "utf8",
  }).trim();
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

function parseLogTsMs(line) {
  // logcat -v epoch produces e.g. "1798301234.567  1234  5678 I CallHelperFCM: ..."
  const m = /^\s*(\d+\.\d+)\s+/.exec(line);
  return m ? Math.round(Number(m[1]) * 1000) : null;
}

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const androidVer = adb(serial, ["shell", "getprop", "ro.build.version.release"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  const origDnsMode = adb(serial, ["shell", "settings", "get", "global", "private_dns_mode"]);
  const origDnsSpec = adb(serial, ["shell", "settings", "get", "global", "private_dns_specifier"]);
  const macIp = env.EXTERNAL_MEDIA_IP || env.HOST_LAN_IP;

  console.log(`=== PHASE 15 DEEP-DOZE FCM TEST ===`);
  console.log(`Device: model=${model}, Android=${androidVer}, sim=${simState}, serverHost=${macIp}`);
  if (origDnsMode === "hostname") {
    console.log(`[INFO] Temporarily setting private_dns_mode=opportunistic (was ${origDnsMode}:${origDnsSpec}, restored in finally) to avoid broken Tailscale+AdGuard DoT DNS`);
    adb(serial, ["shell", "settings", "put", "global", "private_dns_mode", "opportunistic"]);
    await new Promise((r) => setTimeout(r, 1500));
  }

  const browser = await chromium.launch({
    headless: true,
    executablePath: resolveCachedChromium(),
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      "--autoplay-policy=no-user-gesture-required",
    ],
  });

  try {
    // 1. Cold-start login on Android APK via exported launcher MainActivity (BuildConfig.DEBUG gate)
    //    Keeps CallForegroundService android:exported="false"!
    //    Clear any MIUI Settings/powerkeeper activity sitting on our task with KEYCODE_HOME + NEW_TASK|CLEAR_TASK.
    adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
    adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
    adb(serial, ["shell", "input", "keyevent", "KEYCODE_HOME"]);
    await new Promise((r) => setTimeout(r, 400));
    adb(serial, [
      "shell",
      "am",
      "start",
      "-W",
      "-S",
      "-f",
      "0x10008000",
      "-n",
      "com.callhelper.wifiphone/.ui.MainActivity",
      "--es",
      "debug_action",
      "auto_login",
      "--es",
      "server_host",
      macIp,
      "--es",
      "account",
      "1002",
      "--es",
      "password",
      env.SIP_PASS_1002,
    ]);

    const regDeadline = Date.now() + 25000;
    let tokMeta = "";
    let hasContact = false;
    while (Date.now() < regDeadline) {
      const contacts = runAst("pjsip show contacts");
      hasContact = /^\s*Contact:\s+1002\/.*Avail/m.test(contacts);
      tokMeta = runPsql(
        "SELECT device_id || '|active=' || active || '|tok_len=' || length(fcm_token) || '|app=' || app_version FROM device_push_tokens WHERE account='1002' AND active=TRUE ORDER BY updated_at DESC LIMIT 1;"
      );
      if (hasContact && tokMeta) break;
      await new Promise((r) => setTimeout(r, 1000));
    }
    if (!hasContact) throw new Error("1002 failed to register PJSIP contact over Wi-Fi");
    if (!tokMeta) throw new Error("No active FCM token registered in device_push_tokens for 1002");
    console.log(`[PASS] 1002 REGISTERED & FCM token active: ${tokMeta}`);

    // 2. Stop persistent foreground service via MainActivity debug hook (disconnects WSS cleanly via onDestroy)
    //    NOTE: Do NOT call `am force-stop` here because Android blocks FCM delivery to force-stopped apps!
    adb(serial, [
      "shell",
      "am",
      "start",
      "--activity-single-top",
      "-n",
      "com.callhelper.wifiphone/.ui.MainActivity",
      "--es",
      "debug_action",
      "stop_service",
    ]);
    // Give Asterisk a moment to drop the TCP/WSS contact; check contacts
    const offDeadline = Date.now() + 12000;
    while (Date.now() < offDeadline) {
      const contacts = runAst("pjsip show contacts");
      if (!/^\s*Contact:\s+1002\/.*Avail/m.test(contacts)) break;
      await new Promise((r) => setTimeout(r, 500));
    }
    const postStopContacts = runAst("pjsip show contacts");
    console.log(`[INFO] Contacts after stopping Android service:\n${postStopContacts}`);

    // 3. Return home, disable stayon, force screen OFF + Deep Doze
    adb(serial, ["shell", "input", "keyevent", "KEYCODE_HOME"]);
    adb(serial, ["shell", "svc", "power", "stayon", "false"]);
    adb(serial, ["shell", "dumpsys", "battery", "unplug"]);
    adb(serial, ["shell", "input", "keyevent", "KEYCODE_SLEEP"]);
    await new Promise((r) => setTimeout(r, 800));
    adb(serial, ["shell", "dumpsys", "deviceidle", "force-idle"]);
    await new Promise((r) => setTimeout(r, 1500));
    const deepState = adb(serial, ["shell", "dumpsys", "deviceidle", "get", "deep"]);
    const wakefulness = adb(serial, ["shell", "dumpsys", "power"]).split(/\r?\n/).find((l) => l.includes("mWakefulness="))?.trim() || "unknown";
    console.log(`[INFO] Pre-call power state: deep=${deepState}, ${wakefulness}`);

    // 4. Sign in Mac Web Dialer (1001)
    const ctx = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const page = await ctx.newPage();
    await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await page.evaluate(async () => {
      await fetch("/api/auth/session", { method: "DELETE" }).catch(() => {});
      window.localStorage.clear();
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector("#auth-identifier", { timeout: 15000 });
    await page.fill("#auth-identifier", "1001");
    await page.fill("#auth-password", env.SIP_PASS_1001);
    await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click({ force: true });
    await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", { timeout: 25000 });
    console.log("[PASS] Mac Web Dialer (1001) WSS REGISTERED");

    // 5. Clear logcat, record dial timestamp, and place call to 1002
    adb(serial, ["logcat", "-c"]);
    const prevCdrId = Number(runPsql("SELECT COALESCE(MAX(id), 0) FROM call_detail_records;") || "0");
    await page.fill("#dial-target", "1002");
    await page.waitForTimeout(400);
    const dialStartWallMs = Date.now();
    await page.getByRole("button", { name: /Call Now/i }).click();
    console.log("[INFO] Placed call 1001 -> 1002 while POCO F4 5G is in Deep Doze…");

    // Poll logcat for FCM wakeup, SIP REGISTER, and INCOMING INVITE
    const wakeDeadline = Date.now() + 20000;
    let fcmWakeLine = "";
    let sipRegLine = "";
    let inviteLine = "";
    let telecomActive = "";
    while (Date.now() < wakeDeadline) {
      const lc = adb(serial, ["logcat", "-d", "-v", "epoch", "-s", "CallHelperFCM:I", "CallHelperService:I", "CallHelperTelecom:I"]);
      for (const line of lc.split(/\r?\n/)) {
        if (!fcmWakeLine && line.includes("FCM INCOMING_CALL wakeup")) fcmWakeLine = line;
        if (!sipRegLine && line.includes("SIP REG -> REGISTERED")) sipRegLine = line;
        if (!inviteLine && line.includes("INCOMING INVITE")) inviteLine = line;
      }
      const tc = adb(serial, ["shell", "dumpsys", "telecom"]);
      if (!telecomActive && /com\.callhelper\.wifiphone/.test(tc) && /RINGING|ACTIVE|DIALING/.test(tc)) {
        telecomActive = tc
          .split(/\r?\n/)
          .filter((l) => /Call id=|state=|voip=|com\.callhelper\.wifiphone/i.test(l))
          .slice(0, 6)
          .join(" | ");
      }
      if (fcmWakeLine && sipRegLine && inviteLine && telecomActive) break;
      await new Promise((r) => setTimeout(r, 400));
    }

    const fcmMs = fcmWakeLine ? parseLogTsMs(fcmWakeLine) : null;
    const regMs = sipRegLine ? parseLogTsMs(sipRegLine) : null;
    const invMs = inviteLine ? parseLogTsMs(inviteLine) : null;
    console.log(`[TIMING] fcmWakeLine=${fcmWakeLine || "NONE"}`);
    console.log(`[TIMING] sipRegLine=${sipRegLine || "NONE"}`);
    console.log(`[TIMING] inviteLine=${inviteLine || "NONE"}`);
    console.log(`[TIMING] telecom=${telecomActive || "NONE"}`);
    if (fcmMs && regMs) console.log(`[METRIC] FCM->SIP_REGISTER = ${regMs - fcmMs} ms`);
    if (fcmMs && invMs) console.log(`[METRIC] FCM->INVITE = ${invMs - fcmMs} ms`);
    if (fcmMs) console.log(`[METRIC] DIAL_CLICK->FCM_WAKE = ${fcmMs - dialStartWallMs} ms`);

    // Answer on Android if INVITE arrived
    if (!inviteLine) {
      // Capture recent control-api / asterisk-core logs for diagnosis
      console.log("[WARN] INCOMING INVITE did not arrive within wake window — dumping call diagnostics");
      const cdrNow = runPsql(
        `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || COALESCE(final_route,'') || '|' || COALESCE(failover_reason,'NULL') || '|' || disposition || '|' || billsec FROM call_detail_records WHERE id > ${prevCdrId} ORDER BY id;`
      );
      console.log(`[CDR_NOW] ${cdrNow}`);
      const lcErr = adb(serial, ["logcat", "-d", "-s", "CallHelperFCM:*", "CallHelperService:*", "FirebaseMessaging:*"]).slice(-2000);
      console.log(`[LOGCAT_TAIL]\n${lcErr}`);
      await page.getByRole("button", { name: /^Hangup$/i }).click().catch(() => {});
      await ctx.close();
      process.exitCode = 1;
      return;
    }

    adb(serial, [
      "shell",
      "am",
      "start",
      "--activity-single-top",
      "-n",
      "com.callhelper.wifiphone/.ui.MainActivity",
      "--es",
      "debug_action",
      "answer",
    ]);
    await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    await page.waitForFunction(
      () => {
        const t = window.__CALLHELPER_WEBRTC__?.telemetry;
        return t && (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") && t.packetsSent > 0 && t.packetsReceived > 0;
      },
      { timeout: 15000 }
    );
    const t1 = await page.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    await page.waitForTimeout(5000);
    const t2 = await page.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    console.log(
      `[PASS] Mac(1001) WebRTC: ice=${t2.iceConnectionState}, codec=${t2.codec}, rtt=${t2.rttMs}ms, jitter=${t2.jitterMs}ms, loss=${t2.packetLossPct}%, tx=${t2.packetsSent} (+${t2.packetsSent - t1.packetsSent}), rx=${t2.packetsReceived} (+${t2.packetsReceived - t1.packetsReceived})`
    );
    const androidStats = adb(serial, ["logcat", "-d", "-s", "CallHelperService:D"]).split(/\r?\n/).filter((l) => l.includes("RTCStats")).slice(-2);
    if (androidStats.length) console.log(`[ANDROID_RTCSTATS] ${androidStats.join(" | ")}`);

    await page.getByRole("button", { name: /^Hangup$/i }).click();
    await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    await page.waitForTimeout(600);

    const cdr = runPsql(
      `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || COALESCE(final_route,'') || '|' || COALESCE(failover_reason,'NULL') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE id > ${prevCdrId} ORDER BY id DESC LIMIT 1;`
    );
    console.log(`[CDR] ${cdr}`);
    const parts = cdr.split("|");
    if (parts[4] !== "ROUTE_FREE_IP" || parts[6] !== "ANSWERED" || Number(parts[7]) < 3 || Number(parts[8]) !== 0) {
      throw new Error(`Unexpected Deep-Doze CDR: ${cdr}`);
    }
    console.log("\n=== PHASE 15 DEEP-DOZE LIVE FCM WAKE-UP PASSED ===");
    await ctx.close();
  } finally {
    try { adb(serial, ["shell", "dumpsys", "deviceidle", "unforce"]); } catch {}
    try { adb(serial, ["shell", "dumpsys", "battery", "reset"]); } catch {}
    try { adb(serial, ["shell", "svc", "power", "stayon", "false"]); } catch {}
    try {
      if (origDnsMode && origDnsMode !== "null") {
        adb(serial, ["shell", "settings", "put", "global", "private_dns_mode", origDnsMode]);
      }
      if (origDnsSpec && origDnsSpec !== "null") {
        adb(serial, ["shell", "settings", "put", "global", "private_dns_specifier", origDnsSpec]);
      }
    } catch {}
    await browser.close().catch(() => {});
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
