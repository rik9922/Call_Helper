"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  Check,
  Copy,
  Delete,
  Link2,
  Mic,
  MicOff,
  Pause,
  Phone,
  PhoneIncoming,
  PhoneOff,
  Play,
  RefreshCw,
  ShieldCheck,
  Wifi,
} from "lucide-react";
import { api } from "@/lib/api";
import type { CdrRecord, GuestLinkCreated, RouteResolution, VirtualNumber } from "@/lib/types";
import type { SipPhoneApi } from "@/lib/useSipPhone";

interface DialerViewProps {
  accountCode: string;
  numbers: VirtualNumber[];
  activeCli: string;
  onSwitchCli: (numberId: string) => Promise<void>;
  phone: SipPhoneApi;
}

const DIALPAD = [
  ["1", ""],
  ["2", "ABC"],
  ["3", "DEF"],
  ["4", "GHI"],
  ["5", "JKL"],
  ["6", "MNO"],
  ["7", "PQRS"],
  ["8", "TUV"],
  ["9", "WXYZ"],
  ["*", ""],
  ["0", "+"],
  ["#", ""],
];

const EMERGENCY_NUMBERS = new Set(["112", "911", "100", "101", "102", "108", "999"]);

function isEmergencyNumber(raw: string): boolean {
  let compact = raw.trim().replace(/[\s\-().]/g, "");
  if (compact.startsWith("+91")) compact = compact.slice(3);
  else if (compact.startsWith("+")) compact = compact.slice(1);
  return EMERGENCY_NUMBERS.has(compact);
}

const QUICK_TARGETS = [
  { label: "1002 (IP)", value: "1002" },
  { label: "1003 (IP)", value: "1003" },
  { label: "Carrier Echo", value: "+919999000001" },
  { label: "Carrier 1kHz", value: "+919999000002" },
  { label: "Peered ENUM", value: "+919800000001" },
  { label: "Core Echo 600", value: "600" },
];

function formatDuration(sec: number): string {
  const m = Math.floor(sec / 60).toString().padStart(2, "0");
  const s = (sec % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function DialerView({ accountCode, numbers, activeCli, onSwitchCli, phone }: DialerViewProps) {
  const [target, setTarget] = useState("");
  const [routePreview, setRoutePreview] = useState<RouteResolution | null>(null);
  const [routeLoading, setRouteLoading] = useState(false);
  const [activeCdr, setActiveCdr] = useState<CdrRecord | null>(null);
  const [callError, setCallError] = useState<string | null>(null);
  const [switchingCli, setSwitchingCli] = useState(false);
  const [guestLink, setGuestLink] = useState<GuestLinkCreated | null>(null);
  const [creatingLink, setCreatingLink] = useState(false);
  const [copiedLink, setCopiedLink] = useState(false);
  const [guestStatus, setGuestStatus] = useState<string>("");

  const handleCreateGuestLink = async () => {
    setCreatingLink(true);
    setCopiedLink(false);
    setCallError(null);
    try {
      const host = window.location.hostname || "localhost";
      const created = await api.createGuestLink(host, 600);
      setGuestLink(created);
      setGuestStatus("Waiting for guest to open & tap Answer Call…");
    } catch (err) {
      setCallError(err instanceof Error ? err.message : "Failed to create guest call link");
    } finally {
      setCreatingLink(false);
    }
  };

  const handleCopyGuestLink = async () => {
    if (!guestLink) return;
    try {
      await navigator.clipboard.writeText(guestLink.url);
    } catch {
      // Clipboard API may be blocked in headless contexts
    }
    setCopiedLink(true);
    window.setTimeout(() => setCopiedLink(false), 2000);
  };

  // Live Private ENUM route preview (read-only /route/preview endpoint)
  useEffect(() => {
    const cleaned = target.trim();
    if (!cleaned) {
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      setRouteLoading(true);
      try {
        const res = await api.resolveRoute(cleaned, accountCode, false);
        if (!cancelled) setRoutePreview(res);
      } catch {
        if (!cancelled) setRoutePreview(null);
      } finally {
        if (!cancelled) setRouteLoading(false);
      }
    }, 200);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [target, accountCode]);

  // Poll live CDR for the active call ID so the banner flips immediately on IP -> Carrier auto-failover
  useEffect(() => {
    if (phone.callPhase === "IDLE" || !phone.callId) {
      return;
    }
    let cancelled = false;
    const poll = async () => {
      try {
        const rec = await api.getCdrByCallId(phone.callId);
        if (!cancelled && rec) setActiveCdr(rec);
      } catch {
        // Ignore transient network errors while polling active CDR
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 800);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [phone.callPhase, phone.callId]);

  const displayedRoutePreview = target.trim() ? routePreview : null;
  const displayedActiveCdr = phone.callPhase === "IDLE" || !phone.callId ? null : activeCdr;

  const handleDial = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!target.trim()) return;
    if (isEmergencyNumber(target)) {
      setCallError("Emergency numbers (112/100/101/102/108/911) are not supported over Wi-Fi VoIP. Use a SIM-equipped cellular phone.");
      return;
    }
    setCallError(null);
    try {
      await phone.placeCall(target, activeCli);
    } catch (err) {
      setCallError(err instanceof Error ? err.message : "Failed to initiate call");
    }
  };

  const handleKeyPress = (digit: string) => {
    if (phone.callPhase === "ESTABLISHED") {
      phone.sendDtmf(digit);
    }
    setTarget((prev) => prev + digit);
  };

  const handleCliSelect = async (e: React.ChangeEvent<HTMLSelectElement>) => {
    setSwitchingCli(true);
    try {
      await onSwitchCli(e.target.value);
    } finally {
      setSwitchingCli(false);
    }
  };

  const selectableNumbers = numbers.filter((n) => n.number_type === "virtual_did" || n.number_type === "internal_ip");
  const selectedId = selectableNumbers.find((n) => n.number_e164 === activeCli)?.id ?? selectableNumbers[0]?.id ?? "";

  const isFreeIp = displayedRoutePreview?.route_decision === "ROUTE_FREE_IP";
  const inCall = phone.callPhase !== "IDLE";
  const normalizedTarget = target.trim().replace(/[\s\-()]/g, "");
  const isEmergencyTarget = isEmergencyNumber(target);
  const isMockLabCarrier = /^(\+?91)?999900000[1-5]$/.test(normalizedTarget);
  const isRealUnroutedPstn =
    !isEmergencyTarget &&
    Boolean(displayedRoutePreview) &&
    !isFreeIp &&
    !isMockLabCarrier &&
    /^\+?\d{7,15}$/.test(normalizedTarget);

  return (
    <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
      {/* Left column: Multi-Number Switcher + Dialpad */}
      <section className="xl:col-span-5 bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <div className="mb-5">
          <label htmlFor="cli-switcher" className="block text-xs font-medium uppercase tracking-wider text-slate-500 mb-1.5">
            Outbound Caller ID
          </label>
          <select
            id="cli-switcher"
            value={selectedId}
            disabled={switchingCli || selectableNumbers.length === 0}
            onChange={handleCliSelect}
            className="w-full px-3.5 py-2.5 text-sm font-medium bg-slate-50 border border-slate-200 rounded-xl text-slate-900 tabular-nums focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
          >
            {selectableNumbers.length === 0 && <option value="">{activeCli} (default)</option>}
            {selectableNumbers.map((num) => (
              <option key={num.id} value={num.id}>
                {num.number_e164} — {num.label}
                {num.is_default_cli ? " (Active)" : ""}
              </option>
            ))}
          </select>
        </div>

        <form onSubmit={handleDial} className="mb-4">
          <label htmlFor="dial-target" className="sr-only">
            Dial number or SIP extension
          </label>
          <div className="relative flex items-center">
            <input
              id="dial-target"
              type="text"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              placeholder="Enter extension or +91 number"
              className="w-full pl-4 pr-11 py-3.5 text-xl font-semibold tracking-wide text-slate-900 bg-slate-50 border border-slate-200 rounded-xl tabular-nums focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
            />
            {target && (
              <button
                type="button"
                aria-label="Backspace"
                onClick={() => setTarget((prev) => prev.slice(0, -1))}
                className="absolute right-2.5 p-2 text-slate-400 hover:text-slate-700 rounded-lg"
              >
                <Delete className="w-4 h-4" />
              </button>
            )}
          </div>
        </form>

        {/* Live Route Badge / Emergency 112 Guard */}
        <div className="min-h-[42px] mb-5 flex flex-col gap-2">
          {isEmergencyTarget ? (
            <div
              role="alert"
              data-testid="emergency-112-banner"
              className="w-full rounded-xl border border-rose-300 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-900 leading-relaxed"
            >
              <strong>Emergency Calling Unavailable (112):</strong> Wi-Fi VoIP cannot connect emergency services (
              <code className="font-mono">{normalizedTarget}</code>). Please dial{" "}
              <strong>112</strong> directly on a SIM-equipped cellular phone or native dialer.
            </div>
          ) : routeLoading ? (
            <span className="inline-flex items-center gap-2 text-xs text-slate-500 bg-slate-100 px-3 py-1.5 rounded-full">
              Checking Private ENUM…
            </span>
          ) : displayedRoutePreview ? (
            <>
              <div
                data-testid="route-badge"
                className={`w-full flex items-center justify-between gap-2 px-3.5 py-2 rounded-xl border text-xs font-medium ${
                  isFreeIp
                    ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                    : "bg-amber-50 border-amber-200 text-amber-800"
                }`}
              >
                <span className="inline-flex items-center gap-1.5">
                  {isFreeIp ? <ShieldCheck className="w-4 h-4" /> : <Wifi className="w-4 h-4" />}
                  {isFreeIp
                    ? displayedRoutePreview.ip_online === false && displayedRoutePreview.fallback_number
                      ? `IP Offline → Carrier Fallback (${displayedRoutePreview.fallback_number})`
                      : "Free IP / ENUM (₹0)"
                    : "Mock Carrier Fallback (Sim)"}
                </span>
                <span className="tabular-nums font-semibold">
                  {isFreeIp
                    ? displayedRoutePreview.ip_online === false && displayedRoutePreview.fallback_number
                      ? `Sim ₹${(displayedRoutePreview.fallback_route?.cost_per_min_inr ?? 0.35).toFixed(2)}/min`
                      : "₹0.00/min"
                    : `Sim ₹${displayedRoutePreview.cost_per_min_inr.toFixed(2)}/min · ₹0 real`}
                </span>
              </div>
              {isRealUnroutedPstn && (
                <div className="text-[11px] text-amber-900 bg-amber-50/70 border border-amber-200 rounded-lg px-3 py-2 leading-relaxed">
                  <strong>₹0 Local Lab Notice:</strong> Real mobile/PSTN numbers (like{" "}
                  <code className="font-mono">{normalizedTarget}</code>) cannot connect without a paid carrier trunk.
                  Try <code className="font-mono">600</code> (echo), <code className="font-mono">1002</code> (second tab), or{" "}
                  <code className="font-mono">+919999000001</code> (simulated carrier echo).
                </div>
              )}
            </>
          ) : (
            <span className="text-xs text-slate-400">Type a number to preview Private ENUM smart route.</span>
          )}
        </div>

        {/* Dialpad grid */}
        <div className="grid grid-cols-3 gap-2.5 mb-5">
          {DIALPAD.map(([digit, letters]) => (
            <button
              key={digit}
              type="button"
              onClick={() => handleKeyPress(digit)}
              className="h-14 rounded-xl bg-slate-50 hover:bg-slate-100 active:bg-slate-200 border border-slate-200/80 flex flex-col items-center justify-center transition"
            >
              <span className="text-lg font-semibold text-slate-900 tabular-nums leading-none">{digit}</span>
              {letters && <span className="text-[10px] tracking-widest text-slate-400 mt-0.5">{letters}</span>}
            </button>
          ))}
        </div>

        {callError && (
          <div role="alert" className="mb-3 text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-3 py-2">
            {callError}
          </div>
        )}

        <button
          type="button"
          onClick={() => (inCall ? void phone.hangup() : void handleDial())}
          disabled={!inCall && (!target.trim() || isEmergencyTarget || phone.registrationStatus !== "REGISTERED")}
          className={`w-full py-3 rounded-xl text-sm font-semibold text-white flex items-center justify-center gap-2 transition ${
            inCall
              ? "bg-rose-600 hover:bg-rose-700"
              : "bg-emerald-600 hover:bg-emerald-700 disabled:bg-slate-300"
          }`}
        >
          {inCall ? (
            <>
              <PhoneOff className="w-4 h-4" /> End Call
            </>
          ) : (
            <>
              <Phone className="w-4 h-4" /> Call Now
            </>
          )}
        </button>

        <div className="mt-5 pt-4 border-t border-slate-100 space-y-3">
          <button
            type="button"
            data-testid="create-guest-link-btn"
            onClick={() => void handleCreateGuestLink()}
            disabled={creatingLink || phone.registrationStatus !== "REGISTERED"}
            className="w-full py-2.5 px-3 rounded-xl border border-blue-200 bg-blue-50 hover:bg-blue-100 text-blue-800 text-xs font-semibold flex items-center justify-center gap-2 transition disabled:opacity-50"
          >
            <Link2 className="w-4 h-4" />
            {creatingLink ? "Generating 1-Tap Link…" : "Create 1-Tap Free Call Link"}
          </button>

          {guestLink && (
            <div data-testid="guest-link-panel" className="rounded-xl border border-blue-200 bg-slate-50 p-3 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-semibold uppercase tracking-wider text-blue-700">
                  1-Tap Guest Link (10 min · ₹0)
                </span>
                <span className="text-[11px] font-mono text-slate-500">
                  exp {new Date(guestLink.expires_at).toLocaleTimeString()}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <input
                  readOnly
                  data-testid="guest-link-url"
                  value={guestLink.url}
                  className="flex-1 min-w-0 px-2.5 py-1.5 text-[11px] font-mono bg-white border border-slate-200 rounded-lg text-slate-800"
                />
                <button
                  type="button"
                  onClick={() => void handleCopyGuestLink()}
                  className="px-2.5 py-1.5 rounded-lg bg-white border border-slate-200 hover:bg-slate-100 text-xs font-medium text-slate-700 flex items-center gap-1 shrink-0"
                >
                  {copiedLink ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                  {copiedLink ? "Copied" : "Copy Link"}
                </button>
              </div>
              <p className="text-[11px] text-slate-500">{guestStatus}</p>
            </div>
          )}

          <div>
            <p className="text-[11px] font-medium uppercase tracking-wider text-slate-400 mb-2">Quick Lab Targets</p>
            <div className="flex flex-wrap gap-1.5">
              {QUICK_TARGETS.map((item) => (
                <button
                  key={item.value}
                  type="button"
                  onClick={() => setTarget(item.value)}
                  className="px-2.5 py-1 text-xs rounded-full bg-slate-100 hover:bg-slate-200 text-slate-700 transition tabular-nums"
                >
                  {item.label}
                </button>
              ))}
            </div>
            <p className="mt-3 text-[11px] text-slate-500">
              Emergency Disclosure: Wi-Fi VoIP does not support 112/911 emergency calling.
            </p>
          </div>
        </div>
      </section>

      {/* Right column: Call Stage + Live WebRTC Telemetry */}
      <div className="xl:col-span-7 space-y-6">
        {/* Call Stage */}
        <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-slate-900">Active Call Session</h2>
            <span
              data-testid="call-phase"
              className={`px-2.5 py-1 rounded-full text-xs font-medium ${
                phone.callPhase === "ESTABLISHED"
                  ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
                  : phone.callPhase === "INCOMING"
                  ? "bg-blue-50 text-blue-700 border border-blue-200 animate-pulse"
                  : phone.callPhase === "OUTGOING"
                  ? "bg-amber-50 text-amber-700 border border-amber-200"
                  : "bg-slate-100 text-slate-600"
              }`}
            >
              {phone.callPhase}
            </span>
          </div>

          {phone.callPhase === "INCOMING" ? (
            <div className="bg-blue-50 border border-blue-200 rounded-xl p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div className="flex items-center gap-3">
                <div className="w-11 h-11 rounded-full bg-blue-600 text-white flex items-center justify-center">
                  <PhoneIncoming className="w-5 h-5" />
                </div>
                <div>
                  <p className="text-xs font-medium text-blue-700 uppercase tracking-wider">Incoming Call</p>
                  <p className="text-lg font-semibold text-slate-900 tabular-nums">{phone.remoteParty}</p>
                </div>
              </div>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => void phone.answerCall()}
                  className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium flex items-center gap-1.5"
                >
                  <Phone className="w-4 h-4" /> Answer
                </button>
                <button
                  type="button"
                  onClick={() => void phone.rejectCall()}
                  className="px-4 py-2 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-sm font-medium flex items-center gap-1.5"
                >
                  <PhoneOff className="w-4 h-4" /> Reject
                </button>
              </div>
            </div>
          ) : phone.callPhase === "ESTABLISHED" || phone.callPhase === "OUTGOING" ? (
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-5">
              {displayedActiveCdr && (
                <div
                  data-testid="active-route-banner"
                  className={`mb-4 px-3.5 py-2 rounded-xl border text-xs font-medium flex flex-wrap items-center justify-between gap-2 ${
                    (displayedActiveCdr.final_route ?? displayedActiveCdr.route_decision) === "ROUTE_FAILOVER_CARRIER"
                      ? "bg-amber-50 border-amber-300 text-amber-900"
                      : (displayedActiveCdr.final_route ?? displayedActiveCdr.route_decision) === "ROUTE_FREE_IP"
                      ? "bg-emerald-50 border-emerald-200 text-emerald-800"
                      : "bg-amber-50 border-amber-200 text-amber-800"
                  }`}
                >
                  <span>
                    {displayedActiveCdr.ari_rescued || displayedActiveCdr.failover_reason?.startsWith("MIDCALL_")
                      ? "Backup line connected"
                      : (displayedActiveCdr.final_route ?? displayedActiveCdr.route_decision) === "ROUTE_FAILOVER_CARRIER"
                      ? "IP Offline → Auto-Switched to Carrier"
                      : (displayedActiveCdr.final_route ?? displayedActiveCdr.route_decision) === "ROUTE_GUEST_WEB_IP"
                      ? "Guest Web IP ₹0"
                      : (displayedActiveCdr.final_route ?? displayedActiveCdr.route_decision) === "ROUTE_FREE_IP"
                      ? "Free IP ₹0"
                      : "Mock Carrier Direct"}
                  </span>
                  <span className="font-mono text-[11px] tabular-nums">
                    {displayedActiveCdr.ari_rescued || displayedActiveCdr.failover_reason?.startsWith("MIDCALL_")
                      ? `ARI Rescue · ${displayedActiveCdr.rescue_ms ?? displayedActiveCdr.failover_ms ?? 0} ms`
                      : (displayedActiveCdr.final_route ?? displayedActiveCdr.route_decision) === "ROUTE_FAILOVER_CARRIER"
                      ? `${displayedActiveCdr.failover_reason ?? "FAILOVER"}${displayedActiveCdr.failover_ms != null ? ` · ${displayedActiveCdr.failover_ms} ms` : ""}`
                      : `₹${displayedActiveCdr.cost_per_min_inr.toFixed(2)}/min`}
                  </span>
                </div>
              )}
              <div className="flex flex-wrap items-center justify-between gap-4 mb-5">
                <div>
                  <p className="text-xs text-slate-500">
                    {phone.callPhase === "OUTGOING" ? "Calling…" : "Connected with"}
                  </p>
                  <p className="text-2xl font-semibold text-slate-900 tabular-nums">{phone.remoteParty}</p>
                </div>
                <div className="text-right">
                  <p className="text-xs text-slate-500">Duration</p>
                  <p className="text-2xl font-mono font-semibold text-slate-900 tabular-nums">
                    {formatDuration(phone.callDurationSec)}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  onClick={phone.toggleMute}
                  className={`px-4 py-2 rounded-lg text-sm font-medium border flex items-center gap-2 transition ${
                    phone.isMuted
                      ? "bg-slate-900 text-white border-slate-900"
                      : "bg-white text-slate-700 border-slate-300 hover:bg-slate-100"
                  }`}
                >
                  {phone.isMuted ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
                  {phone.isMuted ? "Unmute" : "Mute"}
                </button>
                <button
                  type="button"
                  onClick={() => void phone.toggleHold()}
                  disabled={phone.callPhase !== "ESTABLISHED"}
                  className={`px-4 py-2 rounded-lg text-sm font-medium border flex items-center gap-2 transition disabled:opacity-50 ${
                    phone.isHeld
                      ? "bg-amber-600 text-white border-amber-600"
                      : "bg-white text-slate-700 border-slate-300 hover:bg-slate-100"
                  }`}
                >
                  {phone.isHeld ? <Play className="w-4 h-4" /> : <Pause className="w-4 h-4" />}
                  {phone.isHeld ? "Resume" : "Hold"}
                </button>
                <button
                  type="button"
                  onClick={() => void phone.triggerIceRestart()}
                  disabled={phone.callPhase !== "ESTABLISHED"}
                  className="px-4 py-2 rounded-lg text-sm font-medium border bg-white text-slate-700 border-slate-300 hover:bg-slate-100 flex items-center gap-2 disabled:opacity-50"
                >
                  <RefreshCw className="w-4 h-4" /> Restart ICE
                </button>
                <button
                  type="button"
                  onClick={() => void phone.hangup()}
                  className="px-4 py-2 rounded-lg text-sm font-medium bg-rose-600 hover:bg-rose-700 text-white flex items-center gap-2 ml-auto"
                >
                  <PhoneOff className="w-4 h-4" /> Hangup
                </button>
              </div>
            </div>
          ) : (
            <div className="bg-slate-50 border border-dashed border-slate-200 rounded-xl p-6 text-center">
              <p className="text-sm text-slate-600">Ready to place or receive calls on account <strong className="font-mono">{accountCode}</strong>.</p>
              <p className="text-xs text-slate-400 mt-1">{phone.lastEvent}</p>
            </div>
          )}
        </section>

        {/* Live WebRTC Telemetry Panel */}
        <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-2">
              <Activity className="w-4 h-4 text-blue-600" />
              Live WebRTC Telemetry
            </h2>
            <span className="text-xs text-slate-500">ICE restarts: {phone.telemetry.iceRestartCount}</span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
            <TelemetryCard
              label="ICE State"
              value={phone.telemetry.iceConnectionState}
              tone={phone.telemetry.iceConnectionState === "connected" || phone.telemetry.iceConnectionState === "completed" ? "emerald" : "slate"}
              testId="tel-ice-state"
            />
            <TelemetryCard label="Codec" value={phone.telemetry.codec} testId="tel-codec" />
            <TelemetryCard
              label="RTT"
              value={phone.telemetry.rttMs !== null ? `${phone.telemetry.rttMs} ms` : "-"}
              testId="tel-rtt"
            />
            <TelemetryCard
              label="Packet Loss"
              value={phone.telemetry.packetLossPct !== null ? `${phone.telemetry.packetLossPct}%` : "-"}
              testId="tel-loss"
            />
            <TelemetryCard
              label="Bytes Sent"
              value={`${formatBytes(phone.telemetry.bytesSent)} (${phone.telemetry.packetsSent} pkts)`}
              testId="tel-tx"
            />
            <TelemetryCard
              label="Bytes Received"
              value={`${formatBytes(phone.telemetry.bytesReceived)} (${phone.telemetry.packetsReceived} pkts)`}
              testId="tel-rx"
            />
          </div>

          <div className="mt-4 pt-3 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
            <span>
              ICE policy: <code className="font-mono font-semibold text-slate-700">{phone.iceTransportPolicy}</code> · Candidate:{" "}
              <code data-testid="tel-candidate-pair" className="font-mono text-slate-700">
                {phone.telemetry.candidatePairType}
              </code>
              {phone.telemetry.turnServer !== "-" && (
                <> · TURN: <code className="font-mono text-indigo-700">{phone.telemetry.turnServer}</code></>
              )}
            </span>
            <span>WSS: <code className="font-mono text-slate-700">{phone.wssUrl || "not connected"}</code></span>
          </div>
        </section>
      </div>
    </div>
  );
}

function TelemetryCard({
  label,
  value,
  tone = "slate",
  testId,
}: {
  label: string;
  value: string;
  tone?: "emerald" | "slate";
  testId?: string;
}) {
  return (
    <div className="bg-slate-50 border border-slate-200/80 rounded-xl p-3">
      <p className="text-[11px] font-medium uppercase tracking-wider text-slate-500">{label}</p>
      <p
        data-testid={testId}
        className={`mt-1 text-sm font-semibold tabular-nums truncate ${
          tone === "emerald" ? "text-emerald-700" : "text-slate-900"
        }`}
      >
        {value}
      </p>
    </div>
  );
}
