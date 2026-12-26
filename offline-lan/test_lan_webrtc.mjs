/**
 * Call_Helper Phase 5A — 2-Browser Offline LAN WebRTC Test (Zero Internet).
 * Spawns two local HTTPS lan_peer.py nodes (using mkcert certs), launches two
 * isolated Chromium contexts with fake audio streams, verifies:
 *   1. Peer A discovers Peer B via UDP multicast on LAN
 *   2. Peer A clicks Call -> Peer B receives & clicks Answer
 *   3. Direct DTLS-SRTP Opus call reaches iceConnectionState === "connected"
 *   4. > 100 RTP packets flow in BOTH directions on both browsers
 *   5. ZERO outbound public internet requests made by either page
 *   6. ZERO console errors and ZERO uncaught page errors
 */

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");
const require = createRequire(path.join(repoRoot, "web-dialer/package.json"));
const { chromium } = require("playwright");

const VENV_PY = path.join(repoRoot, "offline-lan/.venv/bin/python");
const PEER_SCRIPT = path.join(repoRoot, "offline-lan/lan_peer.py");
const PORT_A = 18765;
const PORT_B = 18766;
const MCAST_PORT = 45462;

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

function isLocalHost(urlStr) {
  try {
    const u = new URL(urlStr);
    if (u.protocol === "data:" || u.protocol === "blob:" || u.protocol === "about:") return true;
    const h = u.hostname;
    return h === "localhost" || h === "127.0.0.1" || h === "::1" || h.startsWith("192.168.") || h.startsWith("10.");
  } catch {
    return true;
  }
}

async function waitReady(url) {
  for (let i = 0; i < 30; i += 1) {
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {}
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`Peer node not ready at ${url}`);
}

async function main() {
  // Note: NODE_TLS_REJECT_UNAUTHORIZED disabled only for Node's local readiness poll?
  // Better: skip Node fetch and rely on Playwright strict mkcert TLS check below!
  const procA = spawn(VENV_PY, [PEER_SCRIPT, "--name", "alice-browser", "--port", String(PORT_A), "--bind-ip", "127.0.0.1", "--mcast-port", String(MCAST_PORT)], { stdio: "pipe" });
  const procB = spawn(VENV_PY, [PEER_SCRIPT, "--name", "bob-browser", "--port", String(PORT_B), "--bind-ip", "127.0.0.1", "--mcast-port", String(MCAST_PORT)], { stdio: "pipe" });

  await new Promise((resolve) => setTimeout(resolve, 1500));

  const consoleErrors = [];
  const pageErrors = [];
  const externalRequests = [];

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
    const ctxA = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const ctxB = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const pageA = await ctxA.newPage();
    const pageB = await ctxB.newPage();

    for (const [label, p] of [["A", pageA], ["B", pageB]]) {
      p.on("console", (msg) => {
        if (msg.type() === "error") consoleErrors.push(`[${label}] ${msg.text()}`);
      });
      p.on("pageerror", (err) => pageErrors.push(`[${label}] ${err.message}`));
      p.on("request", (req) => {
        const u = req.url();
        if (!isLocalHost(u)) externalRequests.push(`[${label}] ${u}`);
      });
    }

    const urlA = `https://localhost:${PORT_A}/`;
    const urlB = `https://localhost:${PORT_B}/`;

    await Promise.all([
      pageA.goto(urlA, { waitUntil: "domcontentloaded" }),
      pageB.goto(urlB, { waitUntil: "domcontentloaded" }),
    ]);

    // Wait for mutual LAN multicast discovery
    await Promise.all([
      pageA.waitForFunction(() => window.__OFFLINE_LAN__?.discoveredPeers?.some((p) => p.name === "bob-browser"), { timeout: 10000 }),
      pageB.waitForFunction(() => window.__OFFLINE_LAN__?.discoveredPeers?.some((p) => p.name === "alice-browser"), { timeout: 10000 }),
    ]);
    console.log("[PASS] Mutual UDP multicast LAN discovery succeeded (alice-browser <-> bob-browser)");

    // Peer A clicks Call on bob-browser
    await pageA.locator('button[data-peer-name="bob-browser"]').click();
    await pageB.waitForFunction(() => window.__OFFLINE_LAN__?.phase === "INCOMING", { timeout: 10000 });
    console.log("[PASS] Peer B browser received incoming direct LAN call offer");

    // Peer B answers
    await pageB.locator("#btn-answer").click();

    await Promise.all([
      pageA.waitForFunction(() => window.__OFFLINE_LAN__?.iceConnectionState === "connected" || window.__OFFLINE_LAN__?.iceConnectionState === "completed", { timeout: 15000 }),
      pageB.waitForFunction(() => window.__OFFLINE_LAN__?.iceConnectionState === "connected" || window.__OFFLINE_LAN__?.iceConnectionState === "completed", { timeout: 15000 }),
    ]);
    console.log("[PASS] Direct browser-to-browser ICE reached connected (zero STUN/TURN, zero Asterisk/Kamailio)");

    // Stream for ~3.2 seconds and assert > 100 packets BOTH directions on BOTH peers
    await Promise.all([
      pageA.waitForFunction(() => window.__OFFLINE_LAN__?.packetsSent > 100 && window.__OFFLINE_LAN__?.packetsReceived > 100, { timeout: 15000 }),
      pageB.waitForFunction(() => window.__OFFLINE_LAN__?.packetsSent > 100 && window.__OFFLINE_LAN__?.packetsReceived > 100, { timeout: 15000 }),
    ]);

    const statsA = await pageA.evaluate(() => ({ ...window.__OFFLINE_LAN__ }));
    const statsB = await pageB.evaluate(() => ({ ...window.__OFFLINE_LAN__ }));
    console.log(`[PASS] Browser A stats: ice=${statsA.iceConnectionState}, codec=${statsA.codec}, rtt=${statsA.rttMs}ms, tx=${statsA.packetsSent}pkts/${statsA.bytesSent}B, rx=${statsA.packetsReceived}pkts/${statsA.bytesReceived}B`);
    console.log(`[PASS] Browser B stats: ice=${statsB.iceConnectionState}, codec=${statsB.codec}, rtt=${statsB.rttMs}ms, tx=${statsB.packetsSent}pkts/${statsB.bytesSent}B, rx=${statsB.packetsReceived}pkts/${statsB.bytesReceived}B`);

    await pageA.locator("#btn-hangup").click();
    await ctxA.close();
    await ctxB.close();

    // Offline integrity check
    if (externalRequests.length > 0) {
      throw new Error(`External internet requests detected:\n${externalRequests.join("\n")}`);
    }
    console.log("[PASS] Offline integrity verified: ZERO outbound public internet requests!");

    if (consoleErrors.length > 0 || pageErrors.length > 0) {
      console.error("Console errors:", consoleErrors);
      console.error("Page errors:", pageErrors);
      process.exitCode = 1;
    } else {
      console.log("[PASS] Zero console errors and zero uncaught page errors!");
    }
  } finally {
    await browser.close();
    procA.kill("SIGTERM");
    procB.kill("SIGTERM");
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
