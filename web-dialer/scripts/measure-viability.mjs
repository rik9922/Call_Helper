/**
 * Measures actual WebRTC Opus bandwidth/min and ICE restart recovery time
 * on the live local Call_Helper lab.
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

function resolveCachedChromium() {
  const cacheDir = path.join(process.env.HOME || "", "Library/Caches/ms-playwright");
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

async function login(page, account, password) {
  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
  await page.fill("#auth-identifier", account);
  await page.fill("#auth-password", password);
  await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
  await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", { timeout: 20000 });
}

async function main() {
  const env = loadEnv(envPath);
  const browser = await chromium.launch({
    headless: true,
    executablePath: resolveCachedChromium(),
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
  });
  try {
    const ctxA = await browser.newContext({ permissions: ["microphone"] });
    const ctxB = await browser.newContext({ permissions: ["microphone"] });
    const pageA = await ctxA.newPage();
    const pageB = await ctxB.newPage();

    await Promise.all([login(pageA, "1001", env.SIP_PASS_1001), login(pageB, "1002", env.SIP_PASS_1002)]);
    await pageA.waitForTimeout(1000);

    await pageA.fill("#dial-target", "1002");
    await pageA.getByRole("button", { name: /Call Now/i }).click();
    await pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 15000 });
    await pageB.getByRole("button", { name: /^Answer$/i }).click();
    await pageA.waitForFunction(
      () => {
        const t = window.__CALLHELPER_WEBRTC__?.telemetry;
        return t && t.iceConnectionState === "connected" && t.packetsSent > 50;
      },
      { timeout: 15000 }
    );

    // Measure Opus payload rate over 5 seconds
    const t0 = await pageA.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry, ts: performance.now() }));
    await pageA.waitForTimeout(5000);
    const t1 = await pageA.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry, ts: performance.now() }));

    const elapsedSec = (t1.lastUpdated - t0.lastUpdated) / 1000;
    const txBytes = t1.bytesSent - t0.bytesSent;
    const rxBytes = t1.bytesReceived - t0.bytesReceived;
    const txPkts = t1.packetsSent - t0.packetsSent;
    const rxPkts = t1.packetsReceived - t0.packetsReceived;

    const txKbps = (txBytes * 8) / elapsedSec / 1000;
    const rxKbps = (rxBytes * 8) / elapsedSec / 1000;
    const txKBPerMin = (txBytes / elapsedSec) * 60 / 1024;
    const rxKBPerMin = (rxBytes / elapsedSec) * 60 / 1024;
    // Include IP(20)+UDP(8)+RTP(12) = 40 B/pkt wire header estimate
    const wireTxKbps = ((txBytes + txPkts * 40) * 8) / elapsedSec / 1000;
    const wireRxKbps = ((rxBytes + rxPkts * 40) * 8) / elapsedSec / 1000;
    const wireTotalKBPerMin = ((txBytes + rxBytes + (txPkts + rxPkts) * 40) / elapsedSec) * 60 / 1024;

    console.log(JSON.stringify({
      opus_sample_window_sec: Number(elapsedSec.toFixed(2)),
      codec: t1.codec,
      rtt_ms: t1.rttMs,
      loss_pct: t1.packetLossPct,
      tx_pkts: txPkts,
      rx_pkts: rxPkts,
      tx_payload_bytes: txBytes,
      rx_payload_bytes: rxBytes,
      tx_payload_kbps: Number(txKbps.toFixed(2)),
      rx_payload_kbps: Number(rxKbps.toFixed(2)),
      tx_payload_kb_per_min: Number(txKBPerMin.toFixed(1)),
      rx_payload_kb_per_min: Number(rxKBPerMin.toFixed(1)),
      wire_tx_kbps_est: Number(wireTxKbps.toFixed(2)),
      wire_rx_kbps_est: Number(wireRxKbps.toFixed(2)),
      wire_bidirectional_kb_per_min_est: Number(wireTotalKBPerMin.toFixed(1)),
    }, null, 2));

    // Measure ICE Restart recovery time
    const beforePkts = t1.packetsSent;
    const r0 = Date.now();
    await pageA.getByRole("button", { name: /Restart ICE/i }).click();
    await pageA.waitForFunction(
      (prevPkts) => {
        const t = window.__CALLHELPER_WEBRTC__?.telemetry;
        return (
          t &&
          t.iceRestartCount >= 1 &&
          (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") &&
          t.packetsSent > prevPkts + 25
        );
      },
      beforePkts,
      { timeout: 15000 }
    );
    const iceRecoveryMs = Date.now() - r0;
    const post = await pageA.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
    console.log(JSON.stringify({
      ice_restart_count: post.iceRestartCount,
      ice_post_state: post.iceConnectionState,
      ice_post_rtt_ms: post.rttMs,
      ice_restart_and_media_resume_ms: iceRecoveryMs,
      call_still_established: await pageA.evaluate(() => window.__CALLHELPER_WEBRTC__.callPhase === "ESTABLISHED"),
    }, null, 2));

    await pageA.getByRole("button", { name: /^Hangup$/i }).click();
    await ctxA.close();
    await ctxB.close();
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
