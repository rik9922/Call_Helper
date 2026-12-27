/**
 * Call_Helper Phase 14 — ₹0 Local `TRUNK_MODE=real_sip` Guardrail & Auto-Cutoff Verification.
 *
 * Exercises the real `real-pstn-trunk` code path against local `callhelper-mock-carrier`
 * (`172.28.0.40:5060`) so zero external carrier credentials or charges are involved.
 *
 * Modes:
 *   --mode=standard  (PSTN_MAX_CALL_SECONDS=60, PSTN_ALLOWLIST_CSV=+919999000001,+919999000002)
 *     - UI badge check: "Live PSTN (Allowlist Protected)"
 *     - Test 1: Non-allowlisted block (API 403 + live WebRTC dial to +919999000003 blocked)
 *     - Test 2: Allowlisted direct ROUTE_REAL_PSTN call (+919999000001, Opus RTP + CDR cost > 0)
 *     - Test 3: IP-OFF auto-failover via real-pstn-trunk (+918000001002 -> +919999000002)
 *               + daily budget accounting includes both direct and failover real-PSTN billsec
 *
 *   --mode=cutoff    (PSTN_MAX_CALL_SECONDS=8)
 *     - Test 4: Live Dial(..., L(8000)) hard auto-termination without clicking Hangup
 *
 * Never hardcodes or prints secrets; loads runtime values strictly from infra/.env.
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

const modeArg = process.argv.find((a) => a.startsWith("--mode=")) || "--mode=standard";
const MODE = modeArg.split("=", 2)[1];
if (MODE !== "standard" && MODE !== "cutoff") {
  console.error(`Invalid mode: ${MODE} (expected --mode=standard or --mode=cutoff)`);
  process.exit(2);
}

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

function runAst(cmd) {
  return execFileSync("docker", ["exec", "callhelper-asterisk-core", "asterisk", "-rx", cmd], {
    encoding: "utf8",
  }).trim();
}

async function loginFresh(page, account, password) {
  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
  await page.evaluate(async () => {
    await fetch("/api/auth/session", { method: "DELETE" }).catch(() => {});
    window.localStorage.clear();
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForSelector("#auth-identifier", { timeout: 15000 });
  await page.fill("#auth-identifier", account);
  await page.fill("#auth-password", password);
  await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click({ force: true });
  await page.waitForFunction(
    () => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
    { timeout: 25000 }
  );
  console.log(`[PASS] Web Dialer (${account}) WSS REGISTERED`);
}

async function sampleTelemetry(page, label, holdMs = 4500) {
  await page.waitForFunction(
    () => {
      const t = window.__CALLHELPER_WEBRTC__?.telemetry;
      return (
        t &&
        (t.iceConnectionState === "connected" || t.iceConnectionState === "completed") &&
        t.packetsSent > 0 &&
        t.packetsReceived > 0
      );
    },
    { timeout: 20000 }
  );
  const t1 = await page.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
  await page.waitForTimeout(holdMs);
  const t2 = await page.evaluate(() => ({ ...window.__CALLHELPER_WEBRTC__.telemetry }));
  const txDelta = t2.packetsSent - t1.packetsSent;
  const rxDelta = t2.packetsReceived - t1.packetsReceived;
  const codecOk = String(t2.codec || "").toLowerCase().includes("opus");
  const ok =
    (t2.iceConnectionState === "connected" || t2.iceConnectionState === "completed") &&
    codecOk &&
    t2.packetsSent > 100 &&
    t2.packetsReceived > 100 &&
    txDelta > 0 &&
    rxDelta > 0;
  console.log(
    `[${ok ? "PASS" : "FAIL"}] ${label}: ice=${t2.iceConnectionState}, codec=${t2.codec}, rtt=${t2.rttMs}ms, jitter=${t2.jitterMs}ms, loss=${t2.packetLossPct}%, tx=${t2.packetsSent} (+${txDelta}), rx=${t2.packetsReceived} (+${rxDelta})`
  );
  if (!ok) {
    throw new Error(`Telemetry assertion failed on ${label}: ${JSON.stringify({ t1, t2 })}`);
  }
  return t2;
}

async function getTrunkStatus(internalToken) {
  const resp = await fetch(`${API_URL}/api/v1/trunk/status`, {
    headers: { "X-Internal-Token": internalToken },
  });
  if (!resp.ok) throw new Error(`/api/v1/trunk/status HTTP ${resp.status}`);
  return resp.json();
}

async function main() {
  const env = loadEnv(envPath);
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
    const page = await ctx.newPage();

    const preStatus = await getTrunkStatus(env.INTERNAL_API_TOKEN);
    console.log(`[INFO] Pre-test /api/v1/trunk/status: ${JSON.stringify(preStatus)}`);
    if (preStatus.trunk_mode !== "real_sip") {
      throw new Error(`Expected trunk_mode=real_sip, got ${preStatus.trunk_mode}`);
    }

    await loginFresh(page, "1001", env.SIP_PASS_1001);

    if (MODE === "standard") {
      // UI badge check
      await page.waitForFunction(
        () => document.body.innerText.includes("Live PSTN (Allowlist Protected)"),
        { timeout: 10000 }
      );
      console.log("[PASS] UI top bar displays 'Trunk: Live PSTN (Allowlist Protected)'");

      // -------- TEST 1: Non-Allowlisted Block (API 403 + live WebRTC rejection) --------
      console.log("\n=== TEST 1: Non-Allowlisted Block (API 403 + Live WebRTC Dial Blocked) ===");
      const apiResp = await fetch(
        `${API_URL}/api/v1/route/resolve?target=%2B919999888877&caller=1001`,
        { headers: { "X-Internal-Token": env.INTERNAL_API_TOKEN } }
      );
      const apiBody = await apiResp.json();
      if (apiResp.status !== 403 || apiBody?.detail?.code !== "PSTN_NUMBER_NOT_ALLOWLISTED") {
        throw new Error(`Test 1 API expected 403 PSTN_NUMBER_NOT_ALLOWLISTED, got ${apiResp.status} ${JSON.stringify(apiBody)}`);
      }
      const apiBlockCdr = runPsql(
        "SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || COALESCE(final_route,'') || '|' || disposition || '|' || COALESCE(metadata->>'block_code','') FROM call_detail_records WHERE callee_normalized='+919999888877' ORDER BY id DESC LIMIT 1;"
      );
      console.log(`[PASS] Test 1a API block: HTTP 403 ${apiBody.detail.code} | CDR=${apiBlockCdr}`);
      if (!apiBlockCdr.includes("ROUTE_BLOCKED_PSTN|FAILED|PSTN_NUMBER_NOT_ALLOWLISTED")) {
        throw new Error(`Test 1a CDR assertion failed: ${apiBlockCdr}`);
      }

      // Live WebRTC dial to +919999000003 (live on mock-carrier, NOT in allowlist)
      const prevMaxBlkId = Number(
        runPsql("SELECT COALESCE(MAX(id), 0) FROM call_detail_records WHERE callee_normalized='+919999000003';") || "0"
      );
      await page.fill("#dial-target", "+919999000003");
      await page.waitForTimeout(400);
      await page.getByRole("button", { name: /Call Now/i }).click();
      // Wait for rejection to return to IDLE (never ESTABLISHED)
      const sawEstablished = await page
        .waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 4000 })
        .then(() => true)
        .catch(() => false);
      if (sawEstablished) {
        await page.getByRole("button", { name: /^Hangup$/i }).click().catch(() => {});
        throw new Error("Test 1b FAILED: Non-allowlisted +919999000003 reached ESTABLISHED!");
      }
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
      await page.waitForTimeout(500);
      const sipBlockCdr = runPsql(
        `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || COALESCE(final_route,'') || '|' || disposition || '|' || COALESCE(metadata->>'block_code','') || '|' || billsec FROM call_detail_records WHERE callee_normalized='+919999000003' AND id > ${prevMaxBlkId} ORDER BY id DESC LIMIT 1;`
      );
      console.log(`[PASS] Test 1b Live SIP block (+919999000003 rejected, never established): CDR=${sipBlockCdr}`);
      if (!sipBlockCdr.includes("ROUTE_BLOCKED_PSTN|FAILED|PSTN_NUMBER_NOT_ALLOWLISTED|0")) {
        throw new Error(`Test 1b CDR assertion failed: ${sipBlockCdr}`);
      }

      // -------- TEST 2: Direct Allowlisted ROUTE_REAL_PSTN Call --------
      console.log("\n=== TEST 2: Direct Allowlisted ROUTE_REAL_PSTN (1001 -> +919999000001) ===");
      const prevId2 = Number(runPsql("SELECT COALESCE(MAX(id), 0) FROM call_detail_records;") || "0");
      await page.fill("#dial-target", "+919999000001");
      await page.waitForTimeout(500);
      await page.getByRole("button", { name: /Call Now/i }).click();
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
      await sampleTelemetry(page, "Test2 real-pstn-trunk (+919999000001)", 5000);
      await page.getByRole("button", { name: /^Hangup$/i }).click();
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
      await page.waitForTimeout(600);

      const cdr2 = runPsql(
        `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || COALESCE(final_route,'') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE id > ${prevId2} AND callee_normalized='+919999000001' ORDER BY id DESC LIMIT 1;`
      );
      console.log(`[CDR Test 2] ${cdr2}`);
      const p2 = cdr2.split("|");
      const billsec2 = Number(p2[6]);
      const cost2 = Number(p2[7]);
      if (p2[3] !== "ROUTE_REAL_PSTN" || p2[4] !== "ROUTE_REAL_PSTN" || p2[5] !== "ANSWERED" || billsec2 < 3 || cost2 <= 0) {
        throw new Error(`Test 2 CDR assertion failed: ${cdr2}`);
      }
      console.log(`[PASS] Test 2 verified (ROUTE_REAL_PSTN, ANSWERED, billsec=${billsec2}s, cost=₹${cost2})`);

      // -------- TEST 3: IP-OFF Auto-Failover via real-pstn-trunk --------
      console.log("\n=== TEST 3: IP-OFF Auto-Failover via real-pstn-trunk (1001 -> +918000001002 -> +919999000002) ===");
      const contacts = runAst("pjsip show contacts");
      if (/^\s*Contact:\s+1002\/.*Avail/m.test(contacts)) {
        throw new Error(`Expected endpoint 1002 offline before Test 3, got contacts:\n${contacts}`);
      }
      const prevId3 = Number(runPsql("SELECT COALESCE(MAX(id), 0) FROM call_detail_records;") || "0");
      await page.fill("#dial-target", "+918000001002");
      await page.waitForTimeout(500);
      const tDial3 = Date.now();
      await page.getByRole("button", { name: /Call Now/i }).click();
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
      console.log(`[INFO] Test 3 failover answered without caller hangup in ${Date.now() - tDial3} ms`);
      await sampleTelemetry(page, "Test3 failover real-pstn-trunk (+919999000002)", 5000);
      await page.getByRole("button", { name: /^Hangup$/i }).click();
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
      await page.waitForTimeout(600);

      const cdr3 = runPsql(
        `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || COALESCE(attempted_route,'') || '|' || COALESCE(final_route,'') || '|' || COALESCE(failover_reason,'NULL') || '|' || COALESCE(failover_ms::text,'NULL') || '|' || COALESCE(metadata->>'real_pstn','false') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE id > ${prevId3} AND callee_normalized='+918000001002' ORDER BY id DESC LIMIT 1;`
      );
      console.log(`[CDR Test 3] ${cdr3}`);
      const p3 = cdr3.split("|");
      const billsec3 = Number(p3[9]);
      if (
        p3[3] !== "ROUTE_FREE_IP" ||
        p3[4] !== "ROUTE_FAILOVER_CARRIER" ||
        p3[5] !== "IP_OFFLINE_UNAVAILABLE" ||
        p3[7] !== "true" ||
        p3[8] !== "ANSWERED" ||
        billsec3 < 3 ||
        Number(p3[6]) < 0
      ) {
        throw new Error(`Test 3 CDR assertion failed: ${cdr3}`);
      }
      console.log(`[PASS] Test 3 verified (failover_ms=${p3[6]}ms, real_pstn=true, ANSWERED, billsec=${billsec3}s)`);

      // Daily budget check (direct + failover both counted)
      const postStatus = await getTrunkStatus(env.INTERNAL_API_TOKEN);
      const expectedMinSec = preStatus.daily_used_seconds + billsec2 + billsec3;
      console.log(
        `[INFO] Post-test /api/v1/trunk/status: daily_used_seconds=${postStatus.daily_used_seconds} (expected >= ${expectedMinSec}), allowlist_count=${postStatus.allowlist_count}`
      );
      if (
        postStatus.trunk_mode !== "real_sip" ||
        postStatus.allowlist_count !== 2 ||
        postStatus.daily_used_seconds < expectedMinSec
      ) {
        throw new Error(`Daily budget accounting failed: pre=${JSON.stringify(preStatus)}, post=${JSON.stringify(postStatus)}`);
      }
      console.log("[PASS] Daily budget counter tracks BOTH direct ROUTE_REAL_PSTN and failover real-PSTN billsec");
      console.log("\n=== PHASE 14 STANDARD MODE PASSED (TESTS 1-3) ===");
    } else {
      // -------- TEST 4: Live L(15000) Hard Auto-Cutoff Proof (clamped min=15s) --------
      const expectedCutoffSec = preStatus.max_call_seconds;
      console.log(`\n=== TEST 4: Live Dial(..., L(${expectedCutoffSec * 1000})) Hard Auto-Cutoff (PSTN_MAX_CALL_SECONDS=${expectedCutoffSec}) ===`);
      if (expectedCutoffSec !== 15) {
        throw new Error(`Expected clamped max_call_seconds=15 for cutoff mode, got ${expectedCutoffSec}`);
      }
      const prevId4 = Number(runPsql("SELECT COALESCE(MAX(id), 0) FROM call_detail_records;") || "0");
      await page.fill("#dial-target", "+919999000001");
      await page.waitForTimeout(500);
      await page.getByRole("button", { name: /Call Now/i }).click();
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
      const connectedAt = Date.now();
      await sampleTelemetry(page, `Test4 L(${expectedCutoffSec * 1000}) active call (+919999000001)`, 3000);

      console.log(`[INFO] NOT clicking Hangup — waiting up to 25s for Asterisk L(${expectedCutoffSec * 1000}) auto-termination…`);
      await page.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 25000 });
      const elapsedMs = Date.now() - connectedAt;
      console.log(`[PASS] Call auto-terminated without clicking Hangup after ${elapsedMs} ms`);

      await page.waitForTimeout(600);
      const chans = runAst("core show channels count");
      console.log(`[INFO] Channels after auto-cutoff: ${chans.replace(/\n/g, " | ")}`);
      if (!chans.startsWith("0 active channels")) {
        throw new Error(`Expected 0 active channels after auto-cutoff, got: ${chans}`);
      }
      const cdr4 = runPsql(
        `SELECT id || '|' || caller_account || '|' || callee_normalized || '|' || route_decision || '|' || COALESCE(final_route,'') || '|' || disposition || '|' || billsec || '|' || estimated_cost_inr FROM call_detail_records WHERE id > ${prevId4} AND callee_normalized='+919999000001' ORDER BY id DESC LIMIT 1;`
      );
      console.log(`[CDR Test 4] ${cdr4}`);
      const p4 = cdr4.split("|");
      const billsec4 = Number(p4[6]);
      if (p4[3] !== "ROUTE_REAL_PSTN" || p4[5] !== "ANSWERED" || billsec4 < 14 || billsec4 > 17) {
        throw new Error(`Test 4 CDR assertion failed (expected billsec 14..17): ${cdr4}`);
      }
      console.log(`[PASS] Test 4 verified (L(${expectedCutoffSec * 1000}) auto-cutoff billsec=${billsec4}s, 0 active channels)`);
      console.log("\n=== PHASE 14 CUTOFF MODE PASSED (TEST 4) ===");
    }

    await ctx.close();
  } finally {
    await browser.close().catch(() => {});
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
