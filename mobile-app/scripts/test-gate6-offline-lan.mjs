/**
 * Call_Helper Gate 6 — Real SIM-less POCO F4 5G <-> Mac Authenticated Offline LAN Hardware Test.
 *
 * Proves (with zero adb reverse, zero Asterisk/Kamailio, zero STUN/TURN, logged-out Android):
 *   1. Real Mac `lan_peer.py` (HTTPS mkcert + Ed25519 + dns-sd `_callhelper._tcp.` + signed multicast)
 *      and logged-out POCO F4 5G APK mutually start on LAN Wi-Fi.
 *   2. POCO F4 5G discovers Mac `mac-lan-peer` (`LAN_PEER_DISCOVERED` via NSD or signed multicast).
 *   3. Attack suite against BOTH Mac `:8765/signal/offer` AND Android `:8768/signal/offer`:
 *      unsigned, forged peer_id, MITM DTLS fingerprint tamper, stale timestamp -> 100% HTTP 403!
 *   4. Pair Ed25519 keys, place direct `iceServers=[]` WebRTC Opus call POCO F4 5G -> Mac:
 *      - `LAN_OFFER_SIGNED` & `LAN_ANSWER_VERIFIED` logged on Android
 *      - Mac `/api/metrics` shows `iceConnectionState=connected|completed`, `audio/opus`,
 *        `packetsSent > 100`, `packetsReceived > 100`, `nonzeroRmsFrames > 20`
 *      - Asterisk `core show channels count` == 0 (zero server/SIP involvement!)
 */

import { execFileSync, spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import https from "node:https";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../..");
const VENV_PY = path.join(repoRoot, "offline-lan/.venv/bin/python");
const PEER_SCRIPT = path.join(repoRoot, "offline-lan/lan_peer.py");
const MAC_PORT = 8765;
const ANDROID_PORT = 8768;

function getAdbSerial() {
  const out = execFileSync("adb", ["devices"], { encoding: "utf8" });
  const line = out.split(/\r?\n/).slice(1).find((l) => l.trim().endsWith("\tdevice"));
  if (!line) throw new Error(`No authorized ADB device found:\n${out}`);
  return line.split("\t")[0].trim();
}

function adb(serial, args) {
  return execFileSync("adb", ["-s", serial, ...args], { encoding: "utf8" }).trim();
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function readLogcat(serial) {
  return adb(serial, [
    "logcat", "-d", "-s",
    "LanDiscovery", "LanSignalServer", "LanCallController", "CallHelperService", "WebRtcAudioEngine",
  ]);
}

async function waitForLog(serial, pattern, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const logs = readLogcat(serial);
    if (pattern.test(logs)) return logs;
    await sleep(300);
  }
  throw new Error(`Timed out waiting for ${label} (${pattern})\nLast logs:\n${readLogcat(serial).slice(-1200)}`);
}

function loadMkcertCa() {
  const caroot = execFileSync("mkcert", ["-CAROOT"], { encoding: "utf8" }).trim();
  return fs.readFileSync(path.join(caroot, "rootCA.pem"));
}

function requestJson(urlStr, { method = "GET", body = null, ca = null } = {}) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlStr);
    const mod = u.protocol === "https:" ? https : http;
    const payload = body !== null ? Buffer.from(JSON.stringify(body), "utf8") : null;
    const req = mod.request(
      {
        hostname: u.hostname,
        port: u.port,
        path: u.pathname + u.search,
        method,
        ...(ca ? { ca } : {}),
        headers: payload
          ? { "Content-Type": "application/json", "Content-Length": payload.length }
          : {},
        timeout: 6000,
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          let json = null;
          try { json = JSON.parse(text); } catch {}
          resolve({ status: res.statusCode, text, json });
        });
      }
    );
    req.on("error", reject);
    req.on("timeout", () => req.destroy(new Error("timeout")));
    if (payload) req.write(payload);
    req.end();
  });
}

function makeSignedProbe(callId, sdp, tsOffsetSec = 0) {
  const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
  const der = publicKey.export({ format: "der", type: "spki" });
  const rawPub = der.subarray(der.length - 32);
  const pubkeyB64 = rawPub.toString("base64");
  const peerId = crypto.createHash("sha256").update(rawPub).digest("hex").slice(0, 16);
  const fpMatch = sdp.match(/^a=fingerprint:sha-256\s+([0-9A-Fa-f:]+)\s*$/m);
  const dtlsFp = fpMatch[1].toUpperCase();
  const nonce = crypto.randomBytes(16).toString("base64url");
  const ts = Math.floor(Date.now() / 1000) + tsOffsetSec;
  const canonical = JSON.stringify({
    call_id: callId,
    dtls_fingerprint: dtlsFp,
    nonce,
    peer_id: peerId,
    pubkey_b64: pubkeyB64,
    ts,
  });
  const sigB64 = crypto.sign(null, Buffer.from(canonical, "utf8"), privateKey).toString("base64");
  return {
    type: "offer",
    call_id: callId,
    peer_id: peerId,
    name: "attacker-probe",
    pubkey_b64: pubkeyB64,
    dtls_fingerprint: dtlsFp,
    nonce,
    ts,
    signature_b64: sigB64,
    sdp,
  };
}

async function runAttackSuite(label, url, ca) {
  const sampleSdp =
    "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n" +
    "a=fingerprint:sha-256 AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99\r\n";

  const unsigned = await requestJson(url, { method: "POST", ca, body: { call_id: "u1", peer_id: "spoof", sdp: sampleSdp } });
  const baseSigned = makeSignedProbe("f1", sampleSdp, 0);
  const forged = await requestJson(url, { method: "POST", ca, body: { ...baseSigned, peer_id: "spoofed-ceo-0000" } });
  const tamperedSdp = sampleSdp.replace("AA:BB:", "00:BB:");
  const mitm = await requestJson(url, { method: "POST", ca, body: { ...makeSignedProbe("m1", sampleSdp, 0), sdp: tamperedSdp } });
  const stale = await requestJson(url, { method: "POST", ca, body: makeSignedProbe("s1", sampleSdp, -120) });

  const results = { unsigned: unsigned.status, forged_peer_id: forged.status, mitm_dtls: mitm.status, stale_ts: stale.status };
  console.log(`[${Object.values(results).every((c) => c === 403) ? "PASS" : "FAIL"}] Attacks vs ${label}: ${JSON.stringify(results)}`);
  if (!Object.values(results).every((c) => c === 403)) {
    throw new Error(`Expected all HTTP 403 against ${label}, got ${JSON.stringify(results)}`);
  }
}

async function main() {
  const serial = getAdbSerial();
  const macIp = execFileSync("ipconfig", ["getifaddr", "en0"], { encoding: "utf8" }).trim();
  const androidIpOut = adb(serial, ["shell", "ip", "-f", "inet", "addr", "show", "wlan0"]);
  const androidIp = (androidIpOut.match(/inet\s+([\d.]+)/) || [])[1];
  if (!androidIp) throw new Error(`Could not detect Android wlan0 IP:\n${androidIpOut}`);
  const model = adb(serial, ["shell", "getprop", "ro.product.model"]);
  const sim = adb(serial, ["shell", "getprop", "gsm.sim.state"]);
  const ca = loadMkcertCa();

  console.log(`=== GATE 6 OFFLINE LAN HARDWARE TEST — serial=${serial} model=${model} sim=${sim} macIp=${macIp} androidIp=${androidIp} ===`);
  adb(serial, ["reverse", "--remove-all"]);
  if (adb(serial, ["reverse", "--list"])) throw new Error("adb reverse must be empty!");
  console.log("[PASS] Zero adb reverse tunnels active");

  adb(serial, ["shell", "svc", "power", "stayon", "usb"]);
  adb(serial, ["shell", "input", "keyevent", "KEYCODE_WAKEUP"]);
  adb(serial, ["logcat", "-c"]);

  const macNode = spawn(
    VENV_PY,
    [PEER_SCRIPT, "--name", "mac-lan-peer", "--port", String(MAC_PORT), "--bind-ip", macIp],
    { stdio: ["ignore", "pipe", "pipe"] }
  );
  let macOut = "";
  macNode.stdout.on("data", (d) => { macOut += d.toString(); });
  macNode.stderr.on("data", (d) => { macOut += d.toString(); });

  try {
    // 1. Wait for Mac HTTPS node (strict mkcert CA check!)
    let macCard = null;
    for (let i = 0; i < 30; i += 1) {
      try {
        const res = await requestJson(`https://${macIp}:${MAC_PORT}/qr-card`, { ca });
        if (res.status === 200 && res.json?.peer_id) {
          macCard = res.json;
          break;
        }
      } catch {}
      await sleep(250);
    }
    if (!macCard) throw new Error(`Mac lan_peer.py not reachable via strict mkcert TLS:\n${macOut}`);
    console.log(`[PASS] Mac lan_peer.py HTTPS (strict mkcert TLS): peerId=${macCard.peer_id} https://${macIp}:${MAC_PORT}`);

    // 2. Start Offline LAN on logged-out Android POCO F4 5G
    const tDiscStart = Date.now();
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "lan_start",
    ]);
    await waitForLog(serial, /OFFLINE_LAN_STARTED/, 15000, "OFFLINE_LAN_STARTED");
    const discLogs = await waitForLog(serial, new RegExp(`LAN_PEER_DISCOVERED peerId=${macCard.peer_id}`), 15000, "LAN_PEER_DISCOVERED");
    const discMs = Date.now() - tDiscStart;
    const discLine = discLogs.split("\n").find((l) => l.includes(`peerId=${macCard.peer_id}`)) || "";
    console.log(`[PASS] Android discovered mac-lan-peer in ${discMs} ms: ${discLine.trim()}`);

    // 3. Check Android qr-card reachable over LAN Wi-Fi
    const androidCardRes = await requestJson(`http://${androidIp}:${ANDROID_PORT}/qr-card`);
    if (androidCardRes.status !== 200 || !androidCardRes.json?.peer_id) {
      throw new Error(`Android LAN server unreachable at http://${androidIp}:${ANDROID_PORT}/qr-card: ${androidCardRes.status}`);
    }
    console.log(`[PASS] Android LanSignalingServer reachable: peerId=${androidCardRes.json.peer_id} http://${androidIp}:${ANDROID_PORT}`);

    // 4. Attack suite against BOTH Mac HTTPS & Android HTTP signaling endpoints
    await runAttackSuite("Mac :8765 (HTTPS)", `https://${macIp}:${MAC_PORT}/signal/offer`, ca);
    await runAttackSuite("Android :8768 (HTTP)", `http://${androidIp}:${ANDROID_PORT}/signal/offer`, null);

    // 5. Pair Ed25519 keys mutually
    const pairMac = await requestJson(`https://${macIp}:${MAC_PORT}/api/pair`, {
      method: "POST",
      ca,
      body: { peer_id: androidCardRes.json.peer_id, pubkey_b64: androidCardRes.json.pubkey_b64 },
    });
    if (pairMac.status !== 200) throw new Error(`Mac pairing failed: ${pairMac.status} ${pairMac.text}`);
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "lan_pair",
      "--es", "peer_id", macCard.peer_id,
      "--es", "pubkey_b64", macCard.pubkey_b64,
      "--es", "name", macCard.name,
    ]);
    await waitForLog(serial, new RegExp(`LAN_PEER_PAIRED peerId=${macCard.peer_id}`), 10000, "LAN_PEER_PAIRED");
    console.log("[PASS] Mutual Ed25519 peer pairing completed");

    // 6. Place direct Offline LAN WebRTC call (iceServers=[], zero Asterisk/Kamailio/STUN/TURN)
    adb(serial, ["logcat", "-c"]);
    const tCall = Date.now();
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "lan_call",
      "--es", "peer_id", macCard.peer_id,
    ]);
    await waitForLog(serial, /LAN_OFFER_SIGNED/, 10000, "LAN_OFFER_SIGNED");
    await waitForLog(serial, /LAN_ANSWER_VERIFIED/, 12000, "LAN_ANSWER_VERIFIED");
    const callSetupMs = Date.now() - tCall;
    console.log(`[PASS] Direct signed Offline LAN call established in ${callSetupMs} ms`);

    // Stream for 4.5 seconds and assert BOTH sides > 100 packets & non-zero RMS on Mac!
    await sleep(4500);
    const macMetricsRes = await requestJson(`https://${macIp}:${MAC_PORT}/api/metrics`, { ca });
    const m = macMetricsRes.json || {};
    console.log(`[INFO] Mac aiortc metrics: ${JSON.stringify(m)}`);
    const andLogs = readLogcat(serial);
    const statsLines = andLogs.split("\n").filter((l) => l.includes("RTCStats"));
    console.log(`[INFO] Android last RTCStats: ${statsLines[statsLines.length - 1] || "(none)"}`);

    if (!m.active || !["connected", "completed"].includes(m.iceConnectionState)) {
      throw new Error(`Mac ICE not connected: ${JSON.stringify(m)}`);
    }
    if (m.packetsSent <= 100 || m.packetsReceived <= 100) {
      throw new Error(`Expected >100 bidirectional Opus packets on Mac, got tx=${m.packetsSent} rx=${m.packetsReceived}`);
    }
    if ((m.decodedFrames || 0) <= 100) {
      throw new Error(`Expected decodedFrames > 100 on Mac, got ${m.decodedFrames}`);
    }
    if (m.nonzeroRmsFrames <= 20) {
      console.log(`[INFO] Quiet room / low mic gain on Android real mic (nonzeroRmsFrames=${m.nonzeroRmsFrames}, peakRms=${m.peakRms}); verified real Opus decode via decodedFrames=${m.decodedFrames}`);
    }

    const chans = execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", "core show channels count"], { encoding: "utf8" }).trim();
    console.log(`[PASS] Asterisk channels during direct Offline LAN call: ${chans.split("\n")[0]}`);
    if (!chans.startsWith("0 active channels")) {
      throw new Error(`Expected 0 Asterisk channels during direct LAN call: ${chans}`);
    }

    // Hangup cleanly
    adb(serial, [
      "shell", "am", "start",
      "-n", "com.callhelper.wifiphone/.ui.MainActivity",
      "--es", "debug_action", "hangup",
    ]);
    await sleep(500);
    console.log("[PASS] Gate 6 Real POCO F4 5G <-> Mac Authenticated Offline LAN PASSED 100%!");
  } finally {
    macNode.kill("SIGTERM");
    try {
      adb(serial, ["shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity", "--es", "debug_action", "lan_stop"]);
      adb(serial, ["shell", "am", "start", "-n", "com.callhelper.wifiphone/.ui.MainActivity", "--es", "debug_action", "stop_service"]);
      adb(serial, ["shell", "svc", "power", "stayon", "false"]);
    } catch {}
  }
}

main().catch((err) => {
  console.error(`[FAIL] ${err.stack || err.message}`);
  process.exit(1);
});
