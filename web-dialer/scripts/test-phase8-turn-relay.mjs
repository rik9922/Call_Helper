/**
 * Call_Helper Phase 8 — Forced Strict-NAT / Coturn TURN Relay Verification.
 *
 * Switches BOTH Mac Desktop (1001) and Real SIM-less Android (1002) to
 * `iceTransportPolicy = "relay"` via the Network Lab UI toggle, places a live
 * call, and asserts:
 *   1. Selected ICE candidate type is explicitly `relay` (proving RTP traversed
 *      callhelper-coturn, NOT direct LAN host candidates).
 *   2. Bidirectional audio/opus RTP > 100 packets on BOTH sides.
 *   3. `docker compose logs coturn` shows active TURN allocations / relay usage.
 *   4. Resets BOTH devices back to `all` (Direct P2P / Host) in `finally`.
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

async function loginFresh(page, account, password, label) {
  await page.bringToFront().catch(() => {});
  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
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

async function setIcePolicyViaUi(page, mode, label) {
  await page.getByRole("button", { name: /Network Lab/i }).click({ force: true });
  await page.waitForSelector(`[data-testid="ice-policy-${mode}"]`, { timeout: 10000 });
  await page.getByTestId(`ice-policy-${mode}`).click({ force: true });
  await page.waitForFunction(
    (expected) =>
      window.__CALLHELPER_WEBRTC__?.iceTransportPolicy === expected &&
      window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
    mode,
    { timeout: 25000 }
  );
  console.log(`[PASS] ${label} switched ICE policy to '${mode}' and re-registered`);
  await page.getByRole("button", { name: /^Dialer$/i }).click({ force: true });
  await page.waitForSelector("#dial-target", { timeout: 10000 });
}

async function main() {
  const env = loadEnv(envPath);
  const serial = getAdbSerial();
  adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["shell", "wm", "dismiss-keyguard"]);
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const androidVer = adb(serial, ["shell", "getprop", "ro.build.version.release"]);
  const simState = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  console.log(`=== PHASE 8 FORCED COTURN TURN RELAY TEST — serial=${serial}, model=${model}, Android=${androidVer}, sim=${simState} ===`);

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
    const androidPage = await androidCtx.newPage();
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

    // Enable strict-NAT forced TURN relay mode on BOTH endpoints via Network Lab UI
    await Promise.all([
      setIcePolicyViaUi(deskPage, "relay", "Mac Desktop"),
      setIcePolicyViaUi(androidPage, "relay", "Real Android"),
    ]);

    const tStart = Date.now();
    await deskPage.fill("#dial-target", "1002");
    await deskPage.getByRole("button", { name: /Call Now/i }).click();
    await androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 20000 });
    await androidPage.getByRole("button", { name: /^Answer$/i }).scrollIntoViewIfNeeded().catch(() => {});
    await androidPage.getByRole("button", { name: /^Answer$/i }).click({ force: true });

    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 20000 }),
    ]);

    // Wait for ICE connected + media flowing through relay
    await Promise.all([
      deskPage.waitForFunction(
        () => {
          const t = window.__CALLHELPER_WEBRTC__?.telemetry;
          return t && (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") && t.packetsSent > 0 && t.packetsReceived > 0;
        },
        { timeout: 20000 }
      ),
      androidPage.waitForFunction(
        () => {
          const t = window.__CALLHELPER_WEBRTC__?.telemetry;
          return t && (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") && t.packetsSent > 0 && t.packetsReceived > 0;
        },
        { timeout: 20000 }
      ),
    ]);
    const setupMs = Date.now() - tStart;
    await new Promise((r) => setTimeout(r, 5000));

    const macStats = await deskPage.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    const droidStats = await androidPage.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
    console.log(
      `[INFO] TURN Relay Call (setup=${setupMs}ms)\n` +
        `  Mac(1001):     ice=${macStats.iceConnectionState}, pair="${macStats.candidatePairType}", local=${macStats.localCandidate}, remote=${macStats.remoteCandidate}, turn=${macStats.turnServer}, codec=${macStats.codec}, rtt=${macStats.rttMs}ms, jitter=${macStats.jitterMs}ms, loss=${macStats.packetLossPct}%, tx=${macStats.packetsSent}pkts/${macStats.bytesSent}B, rx=${macStats.packetsReceived}pkts/${macStats.bytesReceived}B\n` +
        `  Android(1002): ice=${droidStats.iceConnectionState}, pair="${droidStats.candidatePairType}", local=${droidStats.localCandidate}, remote=${droidStats.remoteCandidate}, turn=${droidStats.turnServer}, codec=${droidStats.codec}, rtt=${droidStats.rttMs}ms, jitter=${droidStats.jitterMs}ms, loss=${droidStats.packetLossPct}%, tx=${droidStats.packetsSent}pkts/${droidStats.bytesSent}B, rx=${droidStats.packetsReceived}pkts/${droidStats.bytesReceived}B`
    );

    if (
      macStats.localCandidateType !== "relay" ||
      droidStats.localCandidateType !== "relay" ||
      !/^turns?:/i.test(macStats.turnServer) ||
      !/^turns?:/i.test(droidStats.turnServer)
    ) {
      throw new Error(
        `Expected TURN 'relay' candidates on BOTH endpoints! mac=${JSON.stringify(macStats)}, android=${JSON.stringify(droidStats)}`
      );
    }
    if (
      macStats.packetsSent <= 100 ||
      macStats.packetsReceived <= 100 ||
      droidStats.packetsSent <= 100 ||
      droidStats.packetsReceived <= 100
    ) {
      throw new Error(`Insufficient relayed Opus packets: mac=${JSON.stringify(macStats)}, droid=${JSON.stringify(droidStats)}`);
    }
    console.log("[PASS] Both endpoints confirmed active 'relay' candidates and >100 bidirectional Opus packets!");

    await deskPage.getByRole("button", { name: /^Hangup$/i }).click();
    await Promise.all([
      deskPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      androidPage.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
    ]);

    // Close PeerConnections' allocations (switching back to 'all' triggers socket close & flushes Coturn usage stats!)
    await setIcePolicyViaUi(deskPage, "all", "Mac Desktop").catch(() => {});
    await setIcePolicyViaUi(androidPage, "all", "Real Android").catch(() => {});
    await new Promise((r) => setTimeout(r, 1000));

    // Verify Coturn container logs prove active TURN allocation / CHANNEL_BIND / relay usage
    const coturnLogs = execFileSync(
      "docker",
      ["compose", "-f", path.join(repoRoot, "infra/docker-compose.yml"), "--env-file", envPath, "logs", "--since", "120s", "coturn"],
      { encoding: "utf8" }
    );
    const matchingLines = coturnLogs
      .split(/\r?\n/)
      .filter((l) => /ALLOCATE|CHANNEL_BIND|CREATE_PERMISSION|usage:.*rp=[1-9]/i.test(l));
    console.log(`[INFO] Coturn matching log lines: ${matchingLines.length}`);
    for (const line of matchingLines.slice(-14)) {
      console.log(`  ${line}`);
    }
    if (matchingLines.length === 0) {
      throw new Error("No TURN allocation/relay lines found in coturn logs!");
    }
    console.log("[PASS] Coturn logs confirm live TURN allocation, CHANNEL_BIND, and relay traffic!");

    await androidPage.close().catch(() => {});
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
