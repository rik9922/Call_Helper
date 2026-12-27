import type {
  CdrRecord,
  ConsentRecord,
  ConsentType,
  DpdpExportBundle,
  EnumRecord,
  GuestLinkAccepted,
  GuestLinkCreated,
  GuestLinkPublic,
  NumbersResponse,
  PathTransitionEvent,
  PoolResponse,
  RouteDecision,
  RouteResolution,
  SipCredentials,
  Subscriber,
  TrunkStatus,
  VirtualNumber,
} from "./types";

// Gate 4 (DEF-20): Session JWTs live strictly in HttpOnly; Secure; SameSite=Strict cookies
// stamped server-side by src/proxy.ts (never stored in window.localStorage).
export function getStoredToken(): string | null {
  return null;
}

export async function setSessionCookies(accessToken: string, refreshToken?: string | null): Promise<void> {
  if (typeof window === "undefined") return;
  const res = await fetch("/api/auth/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify({ access_token: accessToken, refresh_token: refreshToken ?? undefined }),
  });
  if (!res.ok) {
    throw new Error(`Failed to persist session cookie (HTTP ${res.status})`);
  }
}

export async function clearSessionCookies(): Promise<void> {
  if (typeof window === "undefined") return;
  await fetch("/api/auth/session", { method: "DELETE", credentials: "same-origin" }).catch(() => {});
}

export function setStoredToken(_token: string | null): void {
  if (typeof window === "undefined") return;
  if (!_token) {
    void clearSessionCookies();
  }
}

async function apiFetch<T>(path: string, options: RequestInit = {}, token?: string | null): Promise<T> {
  const headers = new Headers(options.headers);
  if (!headers.has("Content-Type") && options.body) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const res = await fetch(path, { ...options, headers, credentials: "same-origin", cache: "no-store" });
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

  getTrunkStatus: () => apiFetch<TrunkStatus>("/api/v1/trunk/status"),

  login: (identifier: string, password: string) =>
    apiFetch<{ access_token: string; refresh_token?: string; subscriber: Subscriber }>(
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
    invite_code?: string;
  }) =>
    apiFetch<{ access_token: string; refresh_token?: string; subscriber: Subscriber }>(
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
    apiFetch<{ access_token: string; refresh_token?: string; subscriber: Subscriber }>(
      "/api/v1/auth/ed25519/verify",
      { method: "POST", body: JSON.stringify({ identifier, nonce, signature }) },
      null
    ),

  me: () => apiFetch<Subscriber>("/api/v1/auth/me"),

  getConsents: () => apiFetch<ConsentRecord[]>("/api/v1/auth/consent"),

  recordConsent: (payload: { policy_version: string; consent_type: ConsentType; granted: boolean }) =>
    apiFetch<ConsentRecord>("/api/v1/auth/consent", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  exportMyData: () => apiFetch<DpdpExportBundle>("/api/v1/auth/export"),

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

  resolveRoute: (target: string, _caller?: string, _logCdr = false) => {
    void _caller;
    void _logCdr;
    const qs = new URLSearchParams({ target });
    return apiFetch<RouteResolution>(`/api/v1/route/preview?${qs.toString()}`);
  },

  getCdrs: (limit = 100, routeDecision?: RouteDecision) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (routeDecision) qs.set("route_decision", routeDecision);
    return apiFetch<CdrRecord[]>(`/api/v1/cdrs?${qs.toString()}`);
  },

  getCdrByCallId: (callId: string) =>
    apiFetch<CdrRecord | null>(`/api/v1/cdrs/by-call-id/${encodeURIComponent(callId)}?optional=true`),

  getCallLegs: (callId: string) =>
    apiFetch<{
      call_id: string;
      call_session_id: string | null;
      legs: Array<{
        leg_id: string;
        leg_type: string;
        route_decision: string;
        billsec: number;
        cost_inr: number;
        disposition: string;
      }>;
      cel_events: Array<{ id: number; event_type: string; created_at: string }>;
      split_summary: {
        ip_billsec: number;
        carrier_billsec: number;
        ip_cost_inr: number;
        carrier_cost_inr: number;
      };
    }>(`/api/v1/cdrs/${encodeURIComponent(callId)}/legs`),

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

  getPathTransitions: (limit = 20) =>
    apiFetch<{ account_code: string; transitions: PathTransitionEvent[] }>(
      `/api/v1/path/transitions?limit=${encodeURIComponent(String(limit))}`
    ),
};
