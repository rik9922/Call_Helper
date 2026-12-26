# Cross-Wi-Fi Testing Setup (Tailscale WireGuard P2P, ₹0)

This guide connects a **SIM-less Android or iOS phone on a different Wi-Fi / hotspot network** directly to the Call_Helper stack running on your Apple Silicon Mac — with **₹0 cloud cost and no VPS**.

## Why Tailscale?
- Uses peer-to-peer **WireGuard UDP** tunnels (NAT hole-punching via DERP only for signaling handshake, falling back gracefully if symmetric NAT blocks direct UDP).
- Avoids opening router ports, dynamic DNS, or renting a public IP/VPS.
- Gives your Mac a stable `100.x.y.z` address usable inside SIP `Contact`, `mkcert` SANs, and WebRTC ICE candidates.

## Setup Steps

1. **Install Tailscale (free personal tier)** on both your Mac and test phone:
   ```bash
   brew install --cask tailscale
   ```
   Sign in to the same tailnet on both devices.

2. **Regenerate `mkcert` TLS certificate with your Tailscale IP SAN** and restart TLS services:
   ```bash
   chmod +x infra/scripts/setup-tailscale.sh
   ./infra/scripts/setup-tailscale.sh
   ```

3. **Trust the local `mkcert` root CA on your phone** (one-time, required for browser microphone access over `https://` and `wss://`):
   - Export path: `$(mkcert -CAROOT)/rootCA.pem`
   - **Android:** Settings → Security → Encryption & credentials → Install a certificate → CA certificate
   - **iOS:** AirDrop `rootCA.pem` → Install Profile → Settings → General → About → Certificate Trust Settings → Enable full trust

4. **Check direct P2P latency (WireGuard):**
   ```bash
   tailscale ping <phone-tailscale-name>
   ```
   Confirm output shows `via <direct-ip>:<port>` (not `via DERP(...)`) for minimal voice RTT (< 40 ms typical on Indian fiber/4G Wi-Fi hotspots).

5. **Connect from the remote phone:**
   - **WebRTC Dialer:** Open `https://<mac-tailscale-ip>:3000` and log in as `1002` (password `SIP_PASS_1002` from `infra/.env`).
   - **Linphone (classic SIP):** Register `1002-sip` with domain `callhelper.local` and proxy `sip:<mac-tailscale-ip>:5060`.
   - Dial `1001` (Mac browser) or `+919999000001` (mock carrier echo).

## Notes & Limitations
- While Tailscale routes LAN/tailnet traffic directly, `external_media_address` in `infra/asterisk-core/config/pjsip.conf.tmpl` should match your Tailscale IP (`HOST_LAN_IP=<ts-ip>`) when testing pure remote RTP media over UDP.
- Keep `infra/certs/*.pem` and `infra/.env` gitignored.
