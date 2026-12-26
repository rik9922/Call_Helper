import { NativeEventEmitter, NativeModules, Platform } from "react-native";
import type { IncomingCallPayload, NativeTelecomBridge } from "./types";

/**
 * Unified JS bridge for native lock-screen calling on SIM-less devices:
 *   - Android: android.telecom.ConnectionService + high-priority FCM data-only wake-up
 *   - iOS:     CallKit (CXProvider) + PushKit (PKPushRegistry VoIP push)
 *
 * Keeps calling independent of cellular SIM/MSISDN while giving native full-screen
 * lock-screen ringing, Bluetooth headset buttons, and audio-focus arbitration.
 */
const NativeBridge: NativeTelecomBridge | undefined = NativeModules.CallHelperTelecom;

export const telecomEvents = NativeBridge ? new NativeEventEmitter(NativeModules.CallHelperTelecom) : null;

export async function initializeNativeCalling(): Promise<void> {
  if (!NativeBridge) {
    console.warn(`[CallHelperTelecom] Native module not linked yet on ${Platform.OS}.`);
    return;
  }
  await NativeBridge.registerPhoneAccount();
}

export async function showLockScreenIncomingCall(payload: IncomingCallPayload): Promise<void> {
  if (!NativeBridge) {
    console.log("[CallHelperTelecom] Stub incoming call:", payload);
    return;
  }
  await NativeBridge.displayIncomingCall(payload);
}

export async function endNativeCall(callId: string): Promise<void> {
  if (!NativeBridge) return;
  await NativeBridge.endCall(callId);
}

export async function toggleNativeMute(callId: string, muted: boolean): Promise<void> {
  if (!NativeBridge) return;
  await NativeBridge.setMuted(callId, muted);
}

export async function toggleNativeHold(callId: string, held: boolean): Promise<void> {
  if (!NativeBridge) return;
  await NativeBridge.setOnHold(callId, held);
}
