import { NextRequest, NextResponse } from "next/server";

/**
 * Next.js 16 server-side proxy guard for /api/v1/:path* rewrites.
 *
 * - Strips any client-supplied X-Proxy-Secret and stamps the real server secret so
 *   control-api knows the request traversed this proxy.
 * - Drops client-forged leading X-Forwarded-For hops and preserves only the last hop
 *   appended by Next.js itself (or deletes XFF if absent/single-hop forged), preventing
 *   rate-limiter bypass via rotating X-Forwarded-For headers.
 */
export function proxy(request: NextRequest) {
  const headers = new Headers(request.headers);
  headers.delete("x-proxy-secret");

  // Always drop X-Forwarded-For forwarded from the browser/client in dev mode because
  // Next.js does not reliably append the raw TCP socket peer on HTTP/HTTPS requests.
  // control-api will therefore key on the proxy's peer address (or real peer if set by
  // a trusted reverse proxy in front of Next.js), never on client-supplied XFF values.
  headers.delete("x-forwarded-for");

  const secret = process.env.PROXY_SHARED_SECRET?.trim();
  if (secret) {
    headers.set("x-proxy-secret", secret);
  }

  return NextResponse.next({ request: { headers } });
}

export const config = {
  matcher: ["/api/v1/:path*"],
};
