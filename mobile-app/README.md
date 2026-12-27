# Call_Helper Native Android App (`mobile-app/android/`)

Standalone **Kotlin + Jetpack Compose** Android VoIP client (`com.callhelper.wifiphone`, `minSdk=26`, `targetSdk=34`, `compileSdk=36`) for **SIM-less, Wi-Fi-first calling** with zero SMS OTP.

## Current Architecture
- **Telecom Integration:** Jetpack **`androidx.core:core-telecom:1.1.0`** (`CallsManager`) — registers both incoming and outgoing VoIP calls natively (`CallTelecomManager.kt`).
- **Media Engine:** **`io.github.webrtc-sdk:android:150.7871.10`** (`WebRtcAudioEngine.kt`) — DTLS-SRTP + Opus with hardware AEC/NS and `WIFI_MODE_FULL_LOW_LATENCY` lock.
- **Cryptographic Identity (API 26–36):** **Google Tink `Ed25519Sign`** (`KeystoreEd25519.kt`) — generates RFC 8032 Ed25519 keys compatible across Android 8–16, wrapped at rest with `AndroidKeyStore` AES-256-GCM.
- **Session & Refresh Custody:** `SecureSessionStore.kt` stores AES-256-GCM wrapped JWT + rotating `refresh_token` (`ControlApiClient.kt` auto-refreshes once on HTTP `401`).
- **Background Ringing:** Foreground service (`CallForegroundService.kt`, `phoneCall|microphone`) + optional free Firebase Spark **FCM HTTP v1 data-only** wake-up (`CallHelperFirebaseMessagingService.kt`, applied conditionally only when local gitignored `google-services.json` is present).
- **Local Dev TLS:** `network_security_config.xml` sets `cleartextTrafficPermitted="false"` and trusts `@raw/callhelper_root_ca`. `copyMkcertCa` falls back cleanly to a placeholder comment when `mkcert` is not installed (CI-safe).

## Build & Lint
```bash
cd mobile-app/android
./gradlew lintDebug assembleDebug
```

## Known Tracked Next Steps (Gates 5–6)
See [docs/research/architecture-program/PHASED_IMPLEMENTATION_ROADMAP.md](../docs/research/architecture-program/PHASED_IMPLEMENTATION_ROADMAP.md):
- Replace temporary `SipWssClient.kt` with the unified JSON/WSS client signaling (`ADR-01`, Gate 5).
- Wire `ConnectivityManager.NetworkCallback` + `restartIce()` for `IP→IP` recovery (`DEF-07`, Gate 5).
- Integrate authenticated `NsdManager` + Ed25519-signed offline LAN WebRTC (`DEF-10`, Gate 6).
