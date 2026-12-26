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
    return [
      {
        source: "/api/v1/:path*",
        destination: `${controlApiBase}/api/v1/:path*`,
      },
      {
        source: "/control-health",
        destination: `${controlApiBase}/health`,
      },
    ];
  },
};

export default nextConfig;
