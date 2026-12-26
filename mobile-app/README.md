# Call_Helper Mobile App — Native Lock-Screen Calling Scaffold

React Native + TypeScript blueprint for **SIM-less, Wi-Fi-first native ringing** so a locked phone behaves like a cellular dialer without any SIM card or SMS OTP.

## Architecture

| Platform | Wake-Up Mechanism | Native Call UI & Audio |
| --- | --- | --- |
| **Android** | High-priority **data-only** FCM message (`CallHelperFirebaseMessagingService.kt`) | Self-managed `ConnectionService` (`CallHelperConnectionService.kt`) + `TelecomManager.addNewIncomingCall()` |
| **iOS** | **PushKit** VoIP push (`PushKitManager.swift`) | **CallKit** `CXProvider` (`CallKitManager.swift`) — reported synchronously per iOS 13+ rules |

## Files
- `src/telecom/types.ts` & `src/telecom/CallKeepBridge.ts` — unified JS ↔ Native bridge
- `android/app/src/main/java/com/callhelper/telecom/CallHelperConnectionService.kt`
- `android/app/src/main/java/com/callhelper/telecom/CallHelperFirebaseMessagingService.kt`
- `android/app/src/main/AndroidManifest.telecom.xml`
- `ios/CallHelperTelecom/CallKitManager.swift` & `PushKitManager.swift`

## Wiring Flow (End-to-End)
1. Caller places call → Kamailio / `control-api` checks if callee WSS socket is live.
2. If device is backgrounded/locked, push dispatcher sends **data-only FCM** (Android) or **PushKit VoIP push** (iOS).
3. OS wakes app → native layer triggers **full-screen lock-screen ring** (`ConnectionService` / `CallKit`).
4. App connects WSS (`wss://<host>:8089/ws`), registers, receives re-forked `INVITE`, and binds `react-native-webrtc` audio when the user taps **Answer**.
5. For **zero-internet same-Wi-Fi calls**, `CHANGE_WIFI_MULTICAST_STATE` enables discovery compatible with `offline-lan/lan_peer.py`.

> **Note:** Full Android/iOS binary builds require Android Studio / Xcode SDKs and Firebase/APNs developer accounts (kept out of the ₹0 local lab).
