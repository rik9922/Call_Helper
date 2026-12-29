export interface Subscriber {
  id: string;
  account_code: string;
  display_name: string;
  email: string | null;
  sip_username: string;
  sip_realm: string;
  auth_method: string;
  has_ed25519_key: boolean;
  is_active: boolean;
}

export interface VirtualNumber {
  id: string;
  number_e164: string;
  number_type: "internal_ip" | "virtual_did" | "mock_carrier";
  label: string;
  is_default_cli: boolean;
  pool_status: "available" | "active" | "idle" | "reclaimed";
  is_active?: boolean;
  account_code?: string | null;
  claimed_at?: string | null;
  last_used_at?: string | null;
}

export interface NumbersResponse {
  account_code: string;
  active_cli: string;
  numbers: VirtualNumber[];
}

export interface PoolResponse {
  summary: Record<string, number>;
  numbers: VirtualNumber[];
}

export type RouteDecision =
  | "ROUTE_FREE_IP"
  | "ROUTE_MOCK_CARRIER"
  | "ROUTE_FAILOVER_CARRIER"
  | "ROUTE_GUEST_WEB_IP"
  | "ROUTE_REAL_PSTN"
  | "ROUTE_BLOCKED_PSTN";

export interface TrunkStatus {
  trunk_mode: "mock" | "real_sip" | string;
  real_sip_configured: boolean;
  real_sip_transport: string;
  allowlist_count: number;
  max_call_seconds: number;
  daily_budget_minutes: number;
  daily_used_seconds: number;
  daily_used_minutes: number;
  budget_remaining_minutes: number;
}

export interface RouteReachability {
  online: boolean | null;
  state: string;
  channel_count?: number;
  source: string;
}

export interface RouteResolution {
  call_id: string;
  callee_raw: string;
  callee_normalized: string;
  route_decision: RouteDecision;
  owner_type: string;
  sip_target: string;
  dial_target: string;
  resolved_cli: string;
  cost_per_min_inr: number;
  reason: string;
  cdr_id: number | null;
  primary_route?: {
    route_decision: RouteDecision;
    owner_type: string;
    target: string;
    sip_uri: string;
    dial_target?: string;
    cost_per_min_inr: number;
  };
  fallback_route?: {
    route_decision: RouteDecision;
    target: string;
    sip_target: string;
    dial_target: string;
    cost_per_min_inr: number;
  } | null;
  fallback_number?: string;
  reachability?: RouteReachability;
  ip_online?: boolean | null;
}

export interface CdrRecord {
  id: number;
  call_id: string;
  caller_account: string | null;
  caller_cli: string;
  callee_raw: string;
  callee_normalized: string;
  route_decision: RouteDecision;
  attempted_route?: RouteDecision | null;
  final_route?: RouteDecision | null;
  failover_reason?: string | null;
  failover_ms?: number | null;
  ari_rescued?: boolean;
  ip_billsec?: number;
  carrier_billsec?: number;
  rescue_ms?: number;
  call_session_id?: string;
  sip_target: string;
  cost_per_min_inr: number;
  estimated_cost_inr: number;
  disposition: "ROUTED" | "ANSWERED" | "NO_ANSWER" | "BUSY" | "FAILED";
  duration_sec: number;
  billsec: number;
  started_at: string;
  ended_at: string | null;
}

export interface EnumRecord {
  id: number;
  number_e164: string;
  sip_uri: string;
  owner_type: "local" | "peered_voip";
  priority: number;
  is_reachable: boolean;
  description: string;
  updated_at: string;
}

export interface GuestLinkCreated {
  token: string;
  url: string;
  creator_account: string;
  caller_cli: string;
  guest_sip_user: string;
  status: "PENDING" | "ACTIVE" | "EXPIRED" | "COMPLETED";
  ttl_seconds: number;
  expires_at: string;
  created_at: string;
}

export interface GuestLinkPublic {
  token: string;
  creator_account: string;
  creator_display_name: string;
  caller_cli: string;
  status: "PENDING" | "ACTIVE" | "EXPIRED" | "COMPLETED";
  expires_at: string;
  created_at: string;
  answered_at: string | null;
}

export interface GuestLinkAccepted extends SipCredentials {
  token: string;
  status: string;
  target_account: string;
  creator_display_name: string;
  caller_cli: string;
  expires_at: string;
}

export interface PathTransitionEvent {
  id: number;
  call_session_id: string;
  account_code: string;
  from_path: string;
  to_path: string;
  fsm_state: string;
  trigger_metric: string;
  score_snapshot: Record<string, unknown>;
  transition_ms: number;
  outcome: string;
  created_at: string;
}

export interface NetworkSummary {
  account_code: string;
  trunk_mode: string;
  ari_enabled: boolean;
  ari_connected: boolean;
  my_answered_calls: number;
  my_ip_free_calls: number;
  my_ip_free_seconds: number;
  my_carrier_calls: number;
  my_ip_offload_ratio_pct: number;
  my_estimated_savings_inr: number;
}

export type ConsentType =
  | "dpdp_data_processing"
  | "emergency_112_disclosure"
  | "cdr_retention_notice";

export interface ConsentRecord {
  id: string;
  policy_version: string;
  consent_type: ConsentType;
  granted: boolean;
  ip_address: string | null;
  user_agent: string | null;
  recorded_at: string;
}

export interface DpdpExportBundle {
  exported_at: string;
  dpdp_notice: string;
  subscriber: Subscriber;
  virtual_numbers: VirtualNumber[];
  devices: Array<{
    id: string;
    device_key: string;
    device_label: string | null;
    platform: string;
    revoked_at: string | null;
    created_at: string;
  }>;
  push_tokens: Array<{
    id: string;
    device_id: string;
    platform: string;
    token_preview: string;
    app_version: string;
    active: boolean;
    updated_at: string;
  }>;
  consents: ConsentRecord[];
  cdrs: Array<
    CdrRecord & {
      orig_public_ip?: string | null;
      term_public_ip?: string | null;
    }
  >;
}

export interface SipCredentials {
  sip_username: string;
  sip_password: string;
  sip_domain: string;
  sip_uri: string;
  wss_url: string;
  network_mode?: string;
  media_ip?: string;
  ice_servers: RTCIceServer[];
}

export type IcePolicyMode = "all" | "relay";

export type RegistrationStatus = "DISCONNECTED" | "CONNECTING" | "REGISTERED" | "RECONNECTING" | "ERROR";

export type CallPhase = "IDLE" | "OUTGOING" | "INCOMING" | "ESTABLISHED";

export interface WebRtcTelemetry {
  iceConnectionState: RTCIceConnectionState | "none";
  connectionState: RTCPeerConnectionState | "none";
  iceGatheringState: RTCIceGatheringState | "none";
  candidatePairType: string;
  localCandidateType: string;
  remoteCandidateType: string;
  localCandidate: string;
  remoteCandidate: string;
  turnServer: string;
  codec: string;
  rttMs: number | null;
  jitterMs: number | null;
  packetLossPct: number | null;
  bytesSent: number;
  bytesReceived: number;
  packetsSent: number;
  packetsReceived: number;
  packetsLost: number;
  iceRestartCount: number;
  lastUpdated: number | null;
}

export const EMPTY_TELEMETRY: WebRtcTelemetry = {
  iceConnectionState: "none",
  connectionState: "none",
  iceGatheringState: "none",
  candidatePairType: "-",
  localCandidateType: "-",
  remoteCandidateType: "-",
  localCandidate: "-",
  remoteCandidate: "-",
  turnServer: "-",
  codec: "-",
  rttMs: null,
  jitterMs: null,
  packetLossPct: null,
  bytesSent: 0,
  bytesReceived: 0,
  packetsSent: 0,
  packetsReceived: 0,
  packetsLost: 0,
  iceRestartCount: 0,
  lastUpdated: null,
};
