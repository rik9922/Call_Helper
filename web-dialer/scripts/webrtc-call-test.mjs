/**
 * Call_Helper Phase 4.5 — Full Automated WebRTC E2E Test Suite.
 *
 * Tests:
 *   1. User A (1001) & User B (1002) login + WSS register (strict mkcert TLS)
 *   2. Internal call A (1001) -> B (1002) [Free IP / ENUM, Opus, bidirectional RTP]
 *   3. Peered VoIP ENUM call A (1001) -> +919800000001 [live peer-voip echo, ₹0.00]
 *   4. Mock Carrier call A (1001) -> +919999000001 [Sim ₹0.35/min, live echo]
 *   5. Dynamic Realtime user 1004 signup (zero Asterisk restart) -> WebRTC call 1004 -> 1001
 *   6. Ed25519 browser keypair signup -> Sign Out -> Ed25519 challenge-response login
 *   7. Teardown restores 1001's default CLI back to +918000001001 & removes temp test users
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../..");
const envPath = path.resolve(repoRoot, "infra/.env");
const BASE_URL = process.env.WEB_DIALER_URL || "https://localhost:3000";
const API_URL = process.env.CONTROL_API_URL || "http://127.0.0.1:8000";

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
    const candidate = path.join(cacheDir, d, "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing");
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
      `psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "${sql.replace(/"/g, '\\"')}"`,
    ],
    { encoding: "utf8" }
  );
}

async function restoreDefaultCli1001(password) {
  const loginRes = await fetch(`${API_URL}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ identifier: "1001", password }),
  });
  if (!loginRes.ok) return;
  const { access_token } = await loginRes.json();
  const numsRes = await fetch(`${API_URL}/api/v1/numbers`, {
    headers: { Authorization: `Bearer ${access_token}` },
  });
  if (!numsRes.ok) return;
  const { numbers } = await numsRes.json();
  const primary = numbers.find((n) => n.number_e164 === "+918000001001");
  if (primary && !primary.is_default_cli) {
    await fetch(`${API_URL}/api/v1/numbers/${primary.id}/active-cli`, {
      method: "POST",
      headers: { Authorization: `Bearer ${access_token}` },
    });
    console.log("[CLEANUP] Restored 1001 default CLI to +918000001001");
  }
}

async function cleanupDynamicUsers(accounts) {
  for (const acct of accounts) {
    runPsql(`DELETE FROM ps_endpoints WHERE id='${acct}'; DELETE FROM ps_auths WHERE id='${acct}'; DELETE FROM ps_aors WHERE id='${acct}'; DELETE FROM private_enum_records WHERE number_e164='${acct}'; DELETE FROM subscribers WHERE account_code='${acct}';`);
  }
}

async function loginAndRegister(page, account, password, label) {
  await page.goto(BASE_URL, { waitUntil: "domcontentloaded" });
  await page.fill("#auth-identifier", account);
  await page.fill("#auth-password", password);
  await page.getByRole("button", { name: /Sign In & Connect WebRTC/i }).click();
  await page.waitForSelector('[data-testid="reg-status"]', { timeout: 15000 });
  await page.waitForFunction(
    () => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED",
    { timeout: 20000 }
  );
  console.log(`[PASS] ${label} (${account}) logged in and REGISTERED over ${await page.evaluate(() => window.__CALLHELPER_WEBRTC__.wssUrl)}`);
}

async function waitForRtpFlow(page, label) {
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
  const t1 = await page.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);
  await page.waitForTimeout(3000);
  const t2 = await page.evaluate(() => window.__CALLHELPER_WEBRTC__.telemetry);

  const txDeltaPkts = t2.packetsSent - t1.packetsSent;
  const rxDeltaPkts = t2.packetsReceived - t1.packetsReceived;
  const txDeltaBytes = t2.bytesSent - t1.bytesSent;
  const rxDeltaBytes = t2.bytesReceived - t1.bytesReceived;

  const ok =
    (t2.iceConnectionState === "connected" || t2.iceConnectionState === "completed") &&
    txDeltaPkts > 0 &&
    rxDeltaPkts > 0 &&
    txDeltaBytes > 0 &&
    rxDeltaBytes > 0;

  console.log(
    `[${ok ? "PASS" : "FAIL"}] ${label}: ice=${t2.iceConnectionState}, conn=${t2.connectionState}, ` +
      `pair="${t2.candidatePairType}", codec=${t2.codec}, rtt=${t2.rttMs}ms, loss=${t2.packetLossPct}%, ` +
      `txDelta=+${txDeltaPkts}pkts/+${txDeltaBytes}B, rxDelta=+${rxDeltaPkts}pkts/+${rxDeltaBytes}B`
  );
  if (!ok) {
    throw new Error(`RTP flow check failed on ${label}: ${JSON.stringify({ t1, t2 })}`);
  }
}

async function main() {
  const env = loadEnv(envPath);
  const consoleErrors = [];
  const pageErrors = [];
  const dynamicUsers = [];
  const executablePath = resolveCachedChromium();

  // Pre-clean any leftover dynamic test accounts from aborted runs
  await cleanupDynamicUsers(["1004", "edtest1"]);

  const browser = await chromium.launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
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

    for (const [name, p] of [["A", pageA], ["B", pageB]]) {
      p.on("console", (msg) => {
        if (msg.type() === "error") consoleErrors.push(`[${name}] ${msg.text()}`);
      });
      p.on("pageerror", (err) => pageErrors.push(`[${name}] ${err.message}`));
    }

    console.log("=== STEP 1: Login & WSS Register (1001 & 1002 via PJSIP Realtime) ===");
    await Promise.all([
      loginAndRegister(pageA, "1001", env.SIP_PASS_1001, "Context A"),
      loginAndRegister(pageB, "1002", env.SIP_PASS_1002, "Context B"),
    ]);
    await pageA.waitForTimeout(1000);

    console.log("\n=== STEP 2: Internal WebRTC Call A (1001) -> B (1002) [Free IP / ENUM] ===");
    await pageA.fill("#dial-target", "1002");
    await pageA.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Free IP / ENUM"),
      { timeout: 5000 }
    );
    await pageA.getByRole("button", { name: /Call Now/i }).click();
    await pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 15000 });
    await pageB.getByRole("button", { name: /^Answer$/i }).click();
    await Promise.all([
      pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
      pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
    ]);
    await Promise.all([
      waitForRtpFlow(pageA, "A->B (Caller 1001)"),
      waitForRtpFlow(pageB, "A->B (Callee 1002)"),
    ]);
    await pageA.getByRole("button", { name: /^Hangup$/i }).click();
    await Promise.all([
      pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      pageB.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
    ]);
    console.log("[PASS] Clean hangup A -> B");

    console.log("\n=== STEP 3: Peered VoIP ENUM Call A (1001) -> +919800000001 [Live Echo, ₹0.00] ===");
    await pageA.fill("#dial-target", "+919800000001");
    await pageA.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Free IP / ENUM"),
      { timeout: 5000 }
    );
    await pageA.getByRole("button", { name: /Call Now/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    await waitForRtpFlow(pageA, "A->+919800000001 (Peered VoIP Echo)");
    await pageA.getByRole("button", { name: /^Hangup$/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });
    const peeredCdr = runPsql("SELECT route_decision, disposition, cost_per_min_inr, estimated_cost_inr FROM call_detail_records WHERE callee_normalized='+919800000001' ORDER BY id DESC LIMIT 1;");
    if (!peeredCdr.includes("ROUTE_FREE_IP") || !peeredCdr.includes("0.0000")) {
      throw new Error(`Unexpected peered_voip CDR: ${peeredCdr}`);
    }
    console.log("[PASS] Peered VoIP CDR logged as ROUTE_FREE_IP with ₹0.0000 cost");

    console.log("\n=== STEP 4: Mock Carrier Trunk Call A (1001) -> +919999000001 ===");
    await pageA.fill("#dial-target", "+919999000001");
    await pageA.waitForFunction(
      () => document.querySelector('[data-testid="route-badge"]')?.textContent?.includes("Mock Carrier Fallback"),
      { timeout: 5000 }
    );
    await pageA.getByRole("button", { name: /Call Now/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 });
    await waitForRtpFlow(pageA, "A->+919999000001 (Mock Carrier Echo)");
    await pageA.getByRole("button", { name: /^Hangup$/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 });

    console.log("\n=== STEP 5: Dynamic User 1004 (Zero Asterisk Restart) -> WebRTC Call 1004 -> 1001 ===");
    const pass1004 = `dyn-${Date.now()}-secret`;
    const regRes = await fetch(`${API_URL}/api/v1/auth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        account_code: "1004",
        display_name: "Dynamic User 1004",
        email: "1004@callhelper.local",
        password: pass1004,
        invite_code: env.REGISTRATION_INVITE_CODE || "",
      }),
    });
    if (regRes.status !== 201) {
      throw new Error(`Failed to register 1004: ${regRes.status} ${await regRes.text()}`);
    }
    dynamicUsers.push("1004");

    const endpointsOut = execFileSync(
      "docker",
      [
        "compose",
        "-f",
        path.join(repoRoot, "infra/docker-compose.yml"),
        "--env-file",
        envPath,
        "exec",
        "-T",
        "asterisk-core",
        "asterisk",
        "-rx",
        "pjsip show endpoint 1004",
      ],
      { encoding: "utf8" }
    );
    if (!endpointsOut.includes("Endpoint:  1004/")) {
      throw new Error(`Asterisk Realtime did not display 1004 without restart:\n${endpointsOut}`);
    }
    const rtCols = runPsql("SELECT COALESCE(rtp_timeout::text,'') || '|' || COALESCE(rtp_timeout_hold::text,'') || '|' || COALESCE(timers,'') FROM ps_endpoints WHERE id='1004';").trim();
    if (!rtCols.includes("30|300|yes")) {
      throw new Error(`Expected 1004 ps_endpoints rtp_timeout=30, rtp_timeout_hold=300, timers=yes, got: ${rtCols}`);
    }
    console.log("[PASS] Asterisk PJSIP Realtime shows Endpoint 1004 LIVE with ZERO restart (rtp_timeout=30, rtp_timeout_hold=300, timers=yes)!");

    const ctxC = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const pageC = await ctxC.newPage();
    pageC.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(`[C-1004] ${msg.text()}`);
    });
    pageC.on("pageerror", (err) => pageErrors.push(`[C-1004] ${err.message}`));

    await loginAndRegister(pageC, "1004", pass1004, "Context C (Dynamic)");
    await pageC.waitForTimeout(800);
    await pageC.fill("#dial-target", "1001");
    await pageC.getByRole("button", { name: /Call Now/i }).click();
    await pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "INCOMING", { timeout: 15000 });
    await pageA.getByRole("button", { name: /^Answer$/i }).click();
    await Promise.all([
      pageC.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
      pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "ESTABLISHED", { timeout: 15000 }),
    ]);
    await waitForRtpFlow(pageC, "1004->1001 (Dynamic Caller)");
    await pageC.getByRole("button", { name: /^Hangup$/i }).click();
    await Promise.all([
      pageC.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
      pageA.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.callPhase === "IDLE", { timeout: 10000 }),
    ]);
    // Gate 4 (DEF-20): verify JWT and Ed25519 keys are NOT stored in localStorage
    const lsLeak = await pageC.evaluate(() => {
      const keys = Object.keys(window.localStorage);
      return keys.filter((k) => k === "callhelper_jwt" || k.includes("ed25519"));
    });
    if (lsLeak.length > 0) {
      throw new Error(`Security regression: sensitive keys found in localStorage: ${lsLeak.join(", ")}`);
    }
    console.log("[PASS] Dynamic user 1004 -> 1001 call completed cleanly (0 sensitive keys in localStorage)!");
    await ctxC.close();

    console.log("\n=== STEP 6: Ed25519 Browser Keypair Signup -> Sign Out -> Challenge Login ===");
    const ctxD = await browser.newContext({ ignoreHTTPSErrors: false, permissions: ["microphone"] });
    const pageD = await ctxD.newPage();
    pageD.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(`[D-Ed25519] ${msg.text()}`);
    });
    pageD.on("pageerror", (err) => pageErrors.push(`[D-Ed25519] ${err.message}`));

    await pageD.goto(BASE_URL, { waitUntil: "domcontentloaded" });
    await pageD.getByRole("tab", { name: /Create Account/i }).click();
    await pageD.getByTestId("auth-method-ed25519").click();
    await pageD.fill("#auth-identifier", "edtest1");
    await pageD.fill("#auth-display-name", "Ed25519 UI Test");
    if (env.REGISTRATION_INVITE_CODE) {
      await pageD.fill("#auth-invite-code", env.REGISTRATION_INVITE_CODE);
    }
    dynamicUsers.push("edtest1");
    await pageD.getByRole("button", { name: /Generate Key & Create Account/i }).click();
    await pageD.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", { timeout: 20000 });
    console.log("[PASS] Ed25519 signup generated browser keypair and REGISTERED over WSS");

    await pageD.getByRole("button", { name: /Sign Out/i }).first().click();
    await pageD.waitForSelector("#auth-identifier", { timeout: 10000 });
    await pageD.getByTestId("auth-method-ed25519").click();
    await pageD.fill("#auth-identifier", "edtest1");
    await pageD.getByRole("button", { name: /Sign Challenge & Connect/i }).click();
    await pageD.waitForFunction(() => window.__CALLHELPER_WEBRTC__?.registrationStatus === "REGISTERED", { timeout: 20000 });
    console.log("[PASS] Ed25519 challenge-response login succeeded and re-REGISTERED over WSS!");
    await ctxD.close();

    console.log("\n=== STEP 7: Console & Page Error Audit ===");
    if (consoleErrors.length > 0 || pageErrors.length > 0) {
      console.error("Console errors:", consoleErrors);
      console.error("Page errors:", pageErrors);
      process.exitCode = 1;
    } else {
      console.log("[PASS] Zero console errors and zero uncaught page errors!");
    }

    await ctxA.close();
    await ctxB.close();
  } finally {
    await browser.close();
    await restoreDefaultCli1001(env.SIP_PASS_1001);
    await cleanupDynamicUsers(dynamicUsers);
  }
}

main().catch((err) => {
  console.error("[FAIL]", err);
  process.exit(1);
});
