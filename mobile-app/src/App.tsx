import { useEffect, useState } from "react";
import { initializeNativeCalling } from "./telecom/CallKeepBridge";

/**
 * Call_Helper SIM-less React Native entry scaffold.
 * Connects to:
 *   - Tier 1: Offline LAN P2P WebRTC signaling (offline-lan/lan_peer.py protocol)
 *   - Tier 2: control-api Private ENUM + SIP.js over WSS (₹0)
 *   - Tier 3: Simulated carrier trunk fallback via Asterisk
 */
export default function App() {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    void initializeNativeCalling().finally(() => setReady(true));
  }, []);

  return {
    name: "Call_Helper Mobile Scaffold",
    nativeTelecomReady: ready,
    simRequired: false,
    authModes: ["ed25519", "passkey", "email-password"],
  };
}
