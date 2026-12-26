export type RoutingTier = "TIER_1_OFFLINE_LAN" | "TIER_2_FREE_IP_ENUM" | "TIER_3_CARRIER_TRUNK";

export interface IncomingCallPayload {
  callId: string;
  callerName: string;
  callerUri: string;
  calleeCli: string;
  tier: RoutingTier;
  timestampMs: number;
}

export interface NativeTelecomBridge {
  registerPhoneAccount(): Promise<void>;
  displayIncomingCall(payload: IncomingCallPayload): Promise<void>;
  startOutgoingCall(callId: string, handle: string, displayName: string): Promise<void>;
  endCall(callId: string): Promise<void>;
  setMuted(callId: string, muted: boolean): Promise<void>;
  setOnHold(callId: string, held: boolean): Promise<void>;
}
