import type {
  CdrRecord,
  EnumRecord,
  GuestLinkAccepted,
  GuestLinkCreated,
  GuestLinkPublic,
  NumbersResponse,
  PoolResponse,
  RouteDecision,
  RouteResolution,
  SipCredentials,
  Subscriber,
  TrunkStatus,
  VirtualNumber,
} from "./types";

const TOKEN_STORAGE_KEY = "callhelper_jwt";

export function getStoredToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(TOKEN_STORAGE_KEY);
}

export function setStoredToken(token: string | null): void {
  if (typeof window === "undefined") return;
  if (token) {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
  } else {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  }
}

async function apiFetch<T>(path: string, options: RequestInit = {}, token?: string | null): Promise<T> {
  const authToken = token !== undefined ? token : getStoredToken();
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (authToken) {
    headers.set("Authorization", `Bearer ${authToken}`);
  }

  const res = await fetch(path, { ...options, headers, cache: "no-store" });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch {
      // Ignore parse errors
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => apiFetch<{ status: string; service: string }>("/control-health", {}, null),

  getTrunkStatus: () => apiFetch<TrunkStatus>("/api/v1/trunk/status", {}, null),

  login: (identifier: string, password: string) =>
    apiFetch<{ access_token: string; subscriber: Subscriber }>(
      "/api/v1/auth/login",
      { method: "POST", body: JSON.stringify({ identifier, password }) },
      null
    ),

  register: (payload: {
    account_code: string;
    display_name: string;
    email?: string;
    password?: string;
    ed25519_public_key?: string;
  }) =>
    apiFetch<{ access_token: string; subscriber: Subscriber }>(
      "/api/v1/auth/register",
      { method: "POST", body: JSON.stringify(payload) },
      null
    ),

  ed25519Challenge: (identifier: string) =>
    apiFetch<{ nonce: string; expires_at: string }>(
      "/api/v1/auth/ed25519/challenge",
      { method: "POST", body: JSON.stringify({ identifier }) },
      null
    ),

  ed25519Verify: (identifier: string, nonce: string, signature: string) =>
    apiFetch<{ access_token: string; subscriber: Subscriber }>(
      "/api/v1/auth/ed25519/verify",
      { method: "POST", body: JSON.stringify({ identifier, nonce, signature }) },
      null
    ),

  me: () => apiFetch<Subscriber>("/api/v1/auth/me"),

  getSipCredentials: (host: string) =>
    apiFetch<SipCredentials>(`/api/v1/auth/sip-credentials?host=${encodeURIComponent(host)}`),

  getNumbers: () => apiFetch<NumbersResponse>("/api/v1/numbers"),

  claimNumber: (payload: { number?: string | null; number_type?: "virtual_did" | "internal_ip"; label: string; set_active_cli?: boolean }) =>
    apiFetch<VirtualNumber>("/api/v1/numbers/claim", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  setActiveCli: (numberId: string) =>
    apiFetch<VirtualNumber>(`/api/v1/numbers/${encodeURIComponent(numberId)}/active-cli`, {
      method: "POST",
    }),

  releaseNumber: (numberId: string) =>
    apiFetch<VirtualNumber>(`/api/v1/numbers/${encodeURIComponent(numberId)}/release`, {
      method: "POST",
    }),

  getPool: () => apiFetch<PoolResponse>("/api/v1/numbers/pool"),

  reclaimPool: (idleMinutes: number) =>
    apiFetch<{ idle_threshold_minutes: number; reclaimed_count: number; reclaimed: Array<{ number_e164: string }> }>(
      "/api/v1/numbers/pool/reclaim",
      { method: "POST", body: JSON.stringify({ idle_minutes: idleMinutes }) }
    ),

  resolveRoute: (target: string, caller?: string, logCdr = false) => {
    const qs = new URLSearchParams({ target, log_cdr: String(logCdr) });
    if (caller) qs.set("caller", caller);
    return apiFetch<RouteResolution>(`/api/v1/route/resolve?${qs.toString()}`);
  },

  getCdrs: (limit = 100, routeDecision?: RouteDecision) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (routeDecision) qs.set("route_decision", routeDecision);
    return apiFetch<CdrRecord[]>(`/api/v1/cdrs?${qs.toString()}`);
  },

  getCdrByCallId: (callId: string) =>
    apiFetch<CdrRecord | null>(`/api/v1/cdrs/by-call-id/${encodeURIComponent(callId)}?optional=true`),

  createGuestLink: (host: string, ttlSeconds = 600) =>
    apiFetch<GuestLinkCreated>("/api/v1/guest-links", {
      method: "POST",
      body: JSON.stringify({ host, ttl_seconds: ttlSeconds }),
    }),

  getGuestLink: (token: string) =>
    apiFetch<GuestLinkPublic>(`/api/v1/guest-links/${encodeURIComponent(token)}`, {}, null),

  acceptGuestLink: (token: string, host: string) =>
    apiFetch<GuestLinkAccepted>(
      `/api/v1/guest-links/${encodeURIComponent(token)}/accept`,
      { method: "POST", body: JSON.stringify({ host }) },
      null
    ),

  completeGuestLink: (token: string) =>
    apiFetch<{ token: string; status: string; guest_sip_user: string }>(
      `/api/v1/guest-links/${encodeURIComponent(token)}/complete`,
      { method: "POST" },
      null
    ),

  getEnum: () => apiFetch<EnumRecord[]>("/api/v1/enum"),

  upsertEnum: (payload: {
    number: string;
    sip_uri: string;
    owner_type: "local" | "peered_voip";
    priority?: number;
    is_reachable?: boolean;
    description?: string;
  }) => apiFetch<EnumRecord>("/api/v1/enum", { method: "POST", body: JSON.stringify(payload) }),
};
