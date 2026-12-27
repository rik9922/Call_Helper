/**
 * Call_Helper Phase 10 — Autonomous Locked-Screen Native Android APK Call Proof.
 *
 * Tests `com.callhelper.wifiphone` directly over Wi-Fi (`wlan0` -> Mac en0 IP)
 * with ZERO `adb reverse` tunnels:
 *   1. Launches native APK & auto-logs in as 1002 over mkcert-trusted HTTPS + WSS.
 *   2. Verifies Asterisk `pjsip show contacts` shows `1002` Avail directly from phone Wi-Fi.
 *   3. Puts phone to sleep (`KEYCODE_SLEEP`) & verifies screen OFF via `dumpsys power`.
 *   4. Mac Desktop Chromium (1001) dials `1002`.
 *   5. Asserts screen wakes within 3s, Android Telecom registers active incoming Call
 *      (`dumpsys telecom` / `logcat`), and answering establishes live two-way Opus RTP
 *      verified by WebRTC stats + PostgreSQL CDR (`ROUTE_FREE_IP`, `ANSWERED`, `billsec >= 3`, ₹0.0000).
 *
 * Never hardcodes an ADB device serial or SIP/DB password.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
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

function getMacWifiIp() {
  return execFileSync("ipconfig", ["getifaddr", "en0"], { encoding: "utf8" }).trim();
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

function getWakefulness(serial) {
  const out = adb(serial, ["shell", "dumpsys", "power"]);
  const m = out.match(/mWakefulness=([A-Za-z]+)/);
  return m ? m[1] : "Unknown";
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

function getContacts() {
  return execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "pjsip show contacts"], {
    encoding: "utf8",
  });
}

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  const macIp = getMacWifiIp();
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const androidVer = adb(serial, ["shell", "getprop", "ro.build.version.release"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  console.log(`=== PHASE 10 NATIVE ANDROID APK LOCKED-SCREEN TEST ===`);
  console.log(`Hardware: serial=${serial}, model=${model}, Android=${androidVer}, sim=${simState}, macWiFi=${macIp}`);

  // Confirm zero adb reverse is needed (remove any prior reverse tunnels for pure Wi-Fi proof)
  try { adb(serial, ["reverse", "--remove-all"]); } catch {}
  try { execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "database deltree registrar/contact"], { encoding: "utf8" }); } catch {}
  adb(serial, ["shell", "svc", "wifi", "enable"]);
  adb(serial, ["shell", "svc", "power", "stayon", "false"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["logcat", "-c"]);

  // Stop stale Chrome/app sessions of 1002 so Asterisk routes strictly to the native APK
  try { adb(serial, ["shell", "am", "force-stop", "com.callhelper.wifiphone"]); } catch {}
  await new Promise((r) => setTimeout(r, 800));

  // Launch native APK and trigger auto-login via MainActivity (CallForegroundService is exported=false)
  adb(serial, [
    "shell",
    "am",
    "start",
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

  // Wait up to 20s for direct Wi-Fi SIP WSS registration
  const regDeadline = Date.now() + 20000;
  let registered = false;
  while (Date.now() < regDeadline) {
    const logs = adb(serial, ["logcat", "-d", "-s", "CallHelperService:I", "SipWssClient:I", "WebRtcAudioEngine:I", "CallTelecomManager:I"]);
    const contacts = getContacts();
    if (logs.includes("SIP REG -> REGISTERED") && /^\s*Contact:\s+1002\//m.test(contacts)) {
      registered = true;
      console.log("[PASS] Native APK registered 1002 directly over Wi-Fi (zero adb reverse!)");
      console.log(contacts.split("\n").filter((l) => l.includes("1002") || l.includes("Contact:")).join("\n"));
      break;
    }
    await new Promise((r) => setTimeout(r, 700));
  }
  if (!registered) {
    const dump = adb(serial, ["logcat", "-d", "-s", "CallHelperService:*", "SipWssClient:*", "CallHelperApp:*", "AndroidRuntime:E"]);
    throw new Error(`Native APK failed to register over Wi-Fi.\nLogcat:\n${dump}\nContacts:\n${getContacts()}`);
  }

  // Launch Mac Desktop Chromium caller (1001)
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
    const ctx = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const deskPage = await ctx.newPage();
    await deskPage.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await deskPage.evaluate(() => window.localStorage.clear());
    await deskPage.evaluate(() => fetch("/api/auth/session", { method: "DELETE", credentials: "same-origin" }).catch(() => {}));
    await deskPage.reload({ waitUntil: "domcontentloaded" });
    await deskPage.waitForSelector("#auth-identifier", { timeout: 15000 });
    await deskPage.fill("#auth-identifier", "1001");
    await deskPage.fill("#auth-password", env.SIP_PASS_1001);
    await deskPage.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", { timeout: 25000 });
    console.log("[PASS] Mac Desktop (1001) REGISTERED");

    // Put SIM-less Android phone to SLEEP (screen OFF / locked)
    adb(serial, ["logcat", "-c"]);
    adb(serial, ["shell", "input", "keyevent", "KEYCODE_SLEEP"]);
    let sleepState = "Awake";
    for (let i = 0; i < 10; i++) {
      await new Promise((r) => setTimeout(r, 300));
      sleepState = getWakefulness(serial);
      if (sleepState === "Asleep" || sleepState === "Dozing") break;
    }
    console.log(`[PASS] Android phone locked/asleep verified: mWakefulness=${sleepState}`);
    if (sleepState === "Awake") {
      throw new Error("Android screen did not turn off after KEYCODE_SLEEP");
    }

    // Place call from Mac (1001) -> Native APK (1002)
    await deskPage.fill("#dial-target", "1002");
    await deskPage.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Free IP / ENUM"),
      { timeout: 5000 }
    );
    const tCall = Date.now();
    await deskPage.getByRole("button", { name: /Call Now/i }).click();

    // Wait until INVITE arrives on Android, measure true INVITE -> screen Awake latency,
    // and verify Core-Telecom registered the incoming Call!
    let tInviteMs = -1;
    let wokeFromInviteMs = -1;
    let telecomSeen = false;
    let dumpsysTelecom = "";
    const wakeDeadline = Date.now() + 12000;
    while (Date.now() < wakeDeadline) {
      const logs = adb(serial, ["logcat", "-d", "-s", "CallHelperService:I", "CallTelecomManager:I"]);
      if (tInviteMs < 0 && logs.includes("INCOMING INVITE")) {
        tInviteMs = Date.now();
      }
      if (tInviteMs >= 0 && wokeFromInviteMs < 0) {
        const wf = getWakefulness(serial);
        if (wf === "Awake") wokeFromInviteMs = Date.now() - tInviteMs;
      }
      if (logs.includes("Adding incoming call to Core-Telecom") || logs.includes("CallControlScope active")) {
        telecomSeen = true;
      }
      if (wokeFromInviteMs >= 0 && telecomSeen) break;
      await new Promise((r) => setTimeout(r, 150));
    }
    // Answer immediately via MainActivity debug intent (CallForegroundService is exported=false)
    adb(serial, [
      "shell",
      "am",
      "start",
      "-n",
      "com.callhelper.wifiphone/.ui.MainActivity",
      "--es",
      "debug_action",
      "answer",
    ]);
    dumpsysTelecom = adb(serial, ["shell", "dumpsys", "telecom"]);
    const totalFromClickMs = Date.now() - tCall;
    console.log(
      `[INFO] Wake latency from INVITE: ${wokeFromInviteMs} ms (total from click incl. Mac ICE gather: ${totalFromClickMs} ms) | Core-Telecom registered: ${telecomSeen}`
    );
    const hasTelecomCall =
      telecomSeen || /com\.callhelper\.wifiphone/i.test(dumpsysTelecom);
    if (wokeFromInviteMs < 0 || wokeFromInviteMs > 3000) {
      throw new Error(`Expected screen wake within 3s of INVITE, measured ${wokeFromInviteMs} ms`);
    }
    if (!hasTelecomCall) {
      throw new Error(`Core-Telecom call not observed!\n${dumpsysTelecom.slice(0, 1200)}`);
    }
    console.log("[PASS] Locked phone WOKE UP and registered native Core-Telecom incoming Call!");
    const telecomSnippet = dumpsysTelecom
      .split(/\r?\n/)
      .filter((l) => /callhelper|Call TC@|RINGING|ACTIVE|SELF_MANAGED/i.test(l))
      .slice(0, 8);
    if (telecomSnippet.length > 0) console.log("  dumpsys telecom:", telecomSnippet.join(" | "));

    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    await deskPage.waitForFunction(
      () => {
        const t = window.__CALLHELPER_WEBRTC__?.telemetry;
        return t && (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") && t.packetsSent > 0 && t.packetsReceived > 0;
      },
      { timeout: 15000 }
    );
    await new Promise((r) => setTimeout(r, 5000));
    const macStats = await deskPage.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    const droidRtc = adb(serial, ["logcat", "-d", "-s", "CallHelperService:D", "WebRtcAudioEngine:I"])
      .split(/\r?\n/)
      .filter((l) => l.includes("RTCStats"))
      .slice(-3);
    console.log(
      `[PASS] Mac(1001) <-> Native APK(1002): ice=${macStats.iceConnectionState}, codec=${macStats.codec}, rtt=${macStats.rttMs}ms, loss=${macStats.packetLossPct}%, tx=${macStats.packetsSent}pkts/${macStats.bytesSent}B, rx=${macStats.packetsReceived}pkts/${macStats.bytesReceived}B`
    );
    if (droidRtc.length > 0) console.log("  Android APK RTCStats:", droidRtc[droidRtc.length - 1]);

    // Hang up cleanly & verify CDR
    await deskPage.getByRole("button", { name: /^Hangup$/i }).click();
    await deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    await new Promise((r) => setTimeout(r, 800));
    const cdr = runPsql(
      "SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || disposition || '|' || billsec || '|' || cost_per_min_inr FROM call_detail_records WHERE caller_account='1001' AND callee_normalized='1002' ORDER BY id DESC LIMIT 1;"
    );
    console.log(`[CDR Phase 10] ${cdr}`);
    const parts = cdr.split("|");
    if (parts[3] !== "ROUTE_FREE_IP" || parts[4] !== "ANSWERED" || Number(parts[5]) < 3 || Number(parts[6]) !== 0) {
      throw new Error(`Phase 10 CDR assertion failed: ${cdr}`);
    }
    console.log("[PASS] Phase 10 CDR verified (ROUTE_FREE_IP, ANSWERED, billsec >= 3, ₹0.0000)");
    await ctx.close();
  } finally {
    await browser.close().catch(() => {});
    try {
      adb(serial, ["shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity", "--es", "debug_action", "stop_service"]);
    } catch {}
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
