import type { NextConfig } from "next";

const controlApiBase = process.env.CONTROL_API_INTERNAL_URL || "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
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
      "/api/v1/guest-links",
      "/api/v1/guest-links/:token([A-Za-z0-9_-]{16,})",
      "/api/v1/guest-links/:token([A-Za-z0-9_-]{16,})/accept",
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
