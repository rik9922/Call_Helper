import fs from "node:fs";
import path from "node:path";
import type { NextConfig } from "next";

const controlApiBase = process.env.CONTROL_API_INTERNAL_URL || "http://127.0.0.1:8000";

function loadInfraEnv(): Record<string, string> {
  const out: Record<string, string> = {};
  const envFile = path.resolve(process.cwd(), "../infra/.env");
  try {
    for (const raw of fs.readFileSync(envFile, "utf8").split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#") || !line.includes("=")) continue;
      const idx = line.indexOf("=");
      out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
    }
  } catch {
    // Ignore when infra/.env is absent (e.g. CI)
  }
  return out;
}

const infraEnv = loadInfraEnv();
// Server-side only (never NEXT_PUBLIC_): shared secret stamped by src/proxy.ts for control-api.
if (!process.env.PROXY_SHARED_SECRET && infraEnv.PROXY_SHARED_SECRET) {
  process.env.PROXY_SHARED_SECRET = infraEnv.PROXY_SHARED_SECRET;
}

function loadAllowedDevOrigins(): string[] {
  const origins = new Set<string>(["localhost", "127.0.0.1"]);
  for (const key of ["HOST_LAN_IP", "HOST_TAILSCALE_IP", "EXTERNAL_MEDIA_IP"]) {
    const val = infraEnv[key];
    if (val) origins.add(val);
  }
  return Array.from(origins);
}

const nextConfig: NextConfig = {
  allowedDevOrigins: loadAllowedDevOrigins(),
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    // Explicit allowlist of browser-facing endpoints only.
    // Internal Asterisk/admin callbacks (/route/resolve, /cdrs/complete, /cdrs/failover,
    // /numbers/pool/reclaim, /guest-links/cleanup, /guest-links/:token/complete) are NOT proxied.
    const allowedPaths = [
      "/api/v1/auth/:path*",
      "/api/v1/numbers",
      "/api/v1/numbers/claim",
      "/api/v1/numbers/pool",
      "/api/v1/numbers/:numberId/active-cli",
      "/api/v1/numbers/:numberId/release",
      "/api/v1/route/preview",
      "/api/v1/enum",
      "/api/v1/trunk/status",
      "/api/v1/cdrs",
      "/api/v1/cdrs/by-call-id/:callId",
      "/api/v1/cdrs/:callId/legs",
      "/api/v1/guest-links",
      "/api/v1/guest-links/:token([A-Za-z0-9_-]{16,})",
      "/api/v1/guest-links/:token([A-Za-z0-9_-]{16,})/accept",
      "/api/v1/devices/push-token",
      "/api/v1/devices/push-token/:deviceId",
      "/api/v1/path/evaluate",
      "/api/v1/path/transitions",
      "/api/v1/network/summary",
    ];
    return [
      ...allowedPaths.map((source) => ({
        source,
        destination: `${controlApiBase}${source}`,
      })),
      {
        source: "/control-health",
        destination: `${controlApiBase}/health`,
      },
    ];
  },
};

export default nextConfig;
