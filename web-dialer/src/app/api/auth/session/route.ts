import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";

export const SESSION_COOKIE = "callhelper_session";
export const REFRESH_COOKIE = "callhelper_refresh";

const COOKIE_OPTS = {
  httpOnly: true,
  secure: true,
  sameSite: "strict" as const,
  path: "/",
};

export async function GET() {
  const jar = await cookies();
  return NextResponse.json({ authenticated: Boolean(jar.get(SESSION_COOKIE)?.value) });
}

export async function POST(request: NextRequest) {
  let body: { access_token?: string; refresh_token?: string } = {};
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON body" }, { status: 400 });
  }
  const accessToken = typeof body.access_token === "string" ? body.access_token.trim() : "";
  if (!accessToken) {
    return NextResponse.json({ detail: "access_token required" }, { status: 400 });
  }
  const res = NextResponse.json({ ok: true });
  res.cookies.set(SESSION_COOKIE, accessToken, { ...COOKIE_OPTS, maxAge: 60 * 60 });
  if (typeof body.refresh_token === "string" && body.refresh_token.trim()) {
    res.cookies.set(REFRESH_COOKIE, body.refresh_token.trim(), { ...COOKIE_OPTS, maxAge: 60 * 60 * 24 * 30 });
  }
  return res;
}

export async function DELETE() {
  const res = NextResponse.json({ ok: true });
  res.cookies.set(SESSION_COOKIE, "", { ...COOKIE_OPTS, maxAge: 0 });
  res.cookies.set(REFRESH_COOKIE, "", { ...COOKIE_OPTS, maxAge: 0 });
  return res;
}
