import { NextRequest, NextResponse } from "next/server";

const SESSION_COOKIE = "callhelper_session";

/**
 * Next.js 16 server-side proxy guard for /api/v1/:path* rewrites.
 *
 * - Strips any client-supplied X-Proxy-Secret and stamps the real server secret so
 *   control-api knows the request traversed this proxy.
 * - DEF-19: When TRUST_UPSTREAM_PROXY=true (production behind Caddy/Nginx), preserves
 *   only the right-most untrusted X-Forwarded-For hop. In local direct dev mode, deletes
 *   client-supplied XFF to prevent rate-limiter bypass via rotating headers.
 * - DEF-20: Reads the HttpOnly `callhelper_session` cookie and stamps Authorization Bearer
 *   server-side when no explicit Authorization header is provided (keeps JWT out of JS/localStorage).
 */
export function proxy(request: NextRequest) {
  const headers = new Headers(request.headers);
  headers.delete("x-proxy-secret");

  if (process.env.TRUST_UPSTREAM_PROXY === "true") {
    const xff = request.headers.get("x-forwarded-for");
    if (xff) {
      const hops = xff
        .split(",")
        .map((h) => h.trim())
        .filter(Boolean);
      const rightMost = hops[hops.length - 1];
      if (rightMost) {
        headers.set("x-forwarded-for", rightMost);
      } else {
        headers.delete("x-forwarded-for");
      }
    }
  } else {
    headers.delete("x-forwarded-for");
  }

  const secret = process.env.PROXY_SHARED_SECRET?.trim();
  if (secret) {
    headers.set("x-proxy-secret", secret);
  }

  if (!headers.has("authorization")) {
    const sessionJwt = request.cookies.get(SESSION_COOKIE)?.value;
    if (sessionJwt) {
      headers.set("authorization", `Bearer ${sessionJwt}`);
    }
  }

  return NextResponse.next({ request: { headers } });
}

export const config = {
  matcher: ["/api/v1/:path*"],
};
