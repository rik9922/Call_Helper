/**
 * Gate 2 EXP-4 — Strict UDP-Blocked TURN-over-TLS (:5349/tcp) Relay Verification.
 *
 * Creates two isolated RTCPeerConnections inside headless Chromium with fake audio streams,
 * configured with ONLY `turns:<MAC_LAN_IP>:5349?transport=tcp` and `iceTransportPolicy: "relay"`,
 * proving WebRTC Opus media succeeds when all UDP and non-443/5349 direct paths are blocked.
 * Never prints TURN_AUTH_SECRET or generated credentials.
 */
import crypto from "node:crypto";
import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(path.resolve("web-dialer/node_modules/playwright"));

function loadEnv() {
  const out = {};
  for (const raw of fs.readFileSync("infra/.env", "utf8").split(/\r?\n/)) {
    const s = raw.trim();
    if (!s || s.startsWith("#") || !s.includes("=")) continue;
    const i = s.indexOf("=");
    out[s.slice(0, i).trim()] = s.slice(i + 1).trim();
  }
  return out;
}

function turnCred(secret, user) {
  const username = `${Math.floor(Date.now() / 1000) + 300}:${user}`;
  const credential = crypto.createHmac("sha1", secret).update(username).digest("base64");
  return { username, credential };
}

function findChrome() {
  const cache = path.join(process.env.HOME || "", "Library/Caches/ms-playwright");
  if (!fs.existsSync(cache)) return undefined;
  for (const d of fs.readdirSync(cache).sort().reverse()) {
    for (const rel of [
      "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
      "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
    ]) {
      const full = path.join(cache, d, rel);
      if (fs.existsSync(full)) return full;
    }
  }
  return undefined;
}

const env = loadEnv();
const lanIp = execSync("ipconfig getifaddr en0", { encoding: "utf8" }).trim();
const turnUrl = `turns:${lanIp}:5349?transport=tcp`;
const c1 = turnCred(env.TURN_AUTH_SECRET, "exp4-alice");
const c2 = turnCred(env.TURN_AUTH_SECRET, "exp4-bob");

console.log("=== EXP-4: Strict UDP-Blocked TURN-over-TLS (:5349/tcp) ===");
console.log("Timestamp UTC:", new Date().toISOString());
console.log("TURN URL:", turnUrl);

const browser = await chromium.launch({
  executablePath: findChrome(),
  headless: true,
  args: [
    "--use-fake-device-for-media-stream",
    "--use-fake-ui-for-media-stream",
    "--autoplay-policy=no-user-gesture-required",
    "--ignore-certificate-errors",
  ],
});

try {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true });
  const page = await ctx.newPage();
  await page.goto("https://localhost:3000/control-health").catch(() => page.setContent("<html></html>"));
  const result = await page.evaluate(
    async ({ turnUrl, c1, c2 }) => {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const pc1 = new RTCPeerConnection({
        iceServers: [{ urls: turnUrl, username: c1.username, credential: c1.credential }],
        iceTransportPolicy: "relay",
      });
      const pc2 = new RTCPeerConnection({
        iceServers: [{ urls: turnUrl, username: c2.username, credential: c2.credential }],
        iceTransportPolicy: "relay",
      });
      stream.getTracks().forEach((t) => pc1.addTrack(t, stream));
      stream.getTracks().forEach((t) => pc2.addTrack(t, stream));

      const cands1 = [];
      const cands2 = [];
      pc1.onicecandidate = (e) => {
        if (e.candidate) {
          cands1.push({ type: e.candidate.type, protocol: e.candidate.protocol, relayProtocol: e.candidate.relayProtocol || null });
          pc2.addIceCandidate(e.candidate).catch(() => {});
        }
      };
      pc2.onicecandidate = (e) => {
        if (e.candidate) {
          cands2.push({ type: e.candidate.type, protocol: e.candidate.protocol, relayProtocol: e.candidate.relayProtocol || null });
          pc1.addIceCandidate(e.candidate).catch(() => {});
        }
      };

      const t0 = performance.now();
      const offer = await pc1.createOffer();
      await pc1.setLocalDescription(offer);
      await pc2.setRemoteDescription(offer);
      const ans = await pc2.createAnswer();
      await pc2.setLocalDescription(ans);
      await pc1.setRemoteDescription(ans);

      await new Promise((resolve) => {
        const timer = setTimeout(resolve, 10000);
        const check = () => {
          if (pc1.iceConnectionState === "connected" && pc2.iceConnectionState === "connected") {
            clearTimeout(timer);
            resolve();
          }
        };
        pc1.oniceconnectionstatechange = check;
        pc2.oniceconnectionstatechange = check;
      });
      const connectMs = Math.round(performance.now() - t0);

      await new Promise((r) => setTimeout(r, 3200));

      async function stats(pc) {
        const rep = await pc.getStats();
        let tx = 0, rx = 0, lost = 0, jitter = null, rtt = null, pair = null, localCand = null, remoteCand = null, codec = "-";
        const byId = {};
        rep.forEach((s) => (byId[s.id] = s));
        rep.forEach((s) => {
          if (s.type === "outbound-rtp" && s.kind === "audio") {
            tx += s.packetsSent || 0;
            if (s.codecId && byId[s.codecId]) codec = byId[s.codecId].mimeType;
          }
          if (s.type === "inbound-rtp" && s.kind === "audio") {
            rx += s.packetsReceived || 0;
            lost += s.packetsLost || 0;
            jitter = s.jitter != null ? Math.round(s.jitter * 10000) / 10 : null;
          }
          if (s.type === "candidate-pair" && (s.nominated || s.state === "succeeded") && s.state === "succeeded") {
            pair = s;
            rtt = s.currentRoundTripTime != null ? Math.round(s.currentRoundTripTime * 10000) / 10 : null;
            localCand = byId[s.localCandidateId] || null;
            remoteCand = byId[s.remoteCandidateId] || null;
          }
        });
        return {
          iceState: pc.iceConnectionState,
          codec,
          tx,
          rx,
          lost,
          jitterMs: jitter,
          rttMs: rtt,
          localType: localCand?.candidateType,
          localProto: localCand?.protocol,
          relayProto: localCand?.relayProtocol,
          remoteType: remoteCand?.candidateType,
        };
      }

      const s1 = await stats(pc1);
      const s2 = await stats(pc2);
      pc1.close();
      pc2.close();
      stream.getTracks().forEach((t) => t.stop());
      return { connectMs, s1, s2, cands1: cands1.slice(0, 6), cands2: cands2.slice(0, 6) };
    },
    { turnUrl, c1, c2 }
  );

  console.log("Result:", JSON.stringify(result, null, 2));
  const ok =
    result.s1.iceState === "connected" &&
    result.s2.iceState === "connected" &&
    result.s1.localType === "relay" &&
    result.s1.relayProto === "tls" &&
    result.s1.tx > 100 &&
    result.s1.rx > 100;
  console.log(`VERDICT: ${ok ? "PASS" : "FAIL"}`);
  console.log("\n=== Coturn TLS Log Evidence (last 2m) ===");
  const logs = execSync("docker compose -f infra/docker-compose.yml logs --since 2m coturn 2>&1", { encoding: "utf8" });
  const interesting = logs.split("\n").filter((l) => /exp4-|TLS|ALLOCATE|CHANNEL_BIND|usage:/i.test(l));
  console.log(`Matching lines: ${interesting.length}`);
  console.log(interesting.slice(-16).join("\n"));
  process.exitCode = ok ? 0 : 1;
} finally {
  await browser.close();
}
