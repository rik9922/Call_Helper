"use client";

import { use, useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Mic,
  MicOff,
  Phone,
  PhoneOff,
  ShieldCheck,
} from "lucide-react";
import {
  Inviter,
  Registerer,
  RegistererState,
  SessionState,
  UserAgent,
  Web,
} from "sip.js";
import type { GuestLinkAccepted, GuestLinkPublic } from "@/lib/types";

type GuestPhase =
  | "LOADING"
  | "READY"
  | "CONNECTING"
  | "RINGING"
  | "ESTABLISHED"
  | "EXPIRED"
  | "ERROR";

interface GuestTelemetry {
  iceConnectionState: string;
  codec: string;
  rttMs: number | null;
  packetsSent: number;
  packetsReceived: number;
  bytesSent: number;
  bytesReceived: number;
  packetLossPct: number | null;
}

const EMPTY_STATS: GuestTelemetry = {
  iceConnectionState: "none",
  codec: "-",
  rttMs: null,
  packetsSent: 0,
  packetsReceived: 0,
  bytesSent: 0,
  bytesReceived: 0,
  packetLossPct: null,
};

declare global {
  interface Window {
    __CALLHELPER_GUEST__?: {
      phase: GuestPhase;
      statusText: string;
      guestSipUser: string;
      telemetry: GuestTelemetry;
    };
  }
}

export default function GuestCallPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = use(params);
  const [phase, setPhase] = useState<GuestPhase>("LOADING");
  const [linkInfo, setLinkInfo] = useState<GuestLinkPublic | null>(null);
  const [statusText, setStatusText] = useState("Checking call link…");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [guestSipUser, setGuestSipUser] = useState("");
  const [isMuted, setIsMuted] = useState(false);
  const [callDurationSec, setCallDurationSec] = useState(0);
  const [telemetry, setTelemetry] = useState<GuestTelemetry>(EMPTY_STATS);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const uaRef = useRef<UserAgent | null>(null);
  const sessionRef = useRef<Inviter | null>(null);
  const statsTimerRef = useRef<number | null>(null);
  const durTimerRef = useRef<number | null>(null);
  const completedRef = useRef(false);

  const clearTimers = useCallback(() => {
    if (statsTimerRef.current !== null) {
      window.clearInterval(statsTimerRef.current);
      statsTimerRef.current = null;
    }
    if (durTimerRef.current !== null) {
      window.clearInterval(durTimerRef.current);
      durTimerRef.current = null;
    }
  }, []);

  const markCompleted = useCallback(async () => {
    if (completedRef.current) return;
    completedRef.current = true;
    try {
      await fetch(`/api/v1/guest-links/${encodeURIComponent(token)}/complete`, {
        method: "POST",
        keepalive: true,
      });
    } catch {
      // Best-effort; Asterisk hangup callback also marks link COMPLETED and purges PJSIP rows
    }
  }, [token]);

  useEffect(() => {
    window.__CALLHELPER_GUEST__ = { phase, statusText, guestSipUser, telemetry };
  }, [phase, statusText, guestSipUser, telemetry]);

  useEffect(() => {
    let cancelled = false;
    fetch(`/api/v1/guest-links/${encodeURIComponent(token)}`, { cache: "no-store" })
      .then(async (res) => {
        if (cancelled) return;
        if (res.status === 410 || res.status === 404) {
          setPhase("EXPIRED");
          setStatusText("This one-time call link has expired.");
          return;
        }
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const data = (await res.json()) as GuestLinkPublic;
        setLinkInfo(data);
        setPhase("READY");
        setStatusText("Tap Answer Call to join with zero app install.");
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setPhase("ERROR");
        setErrorMsg(err instanceof Error ? err.message : "Failed to load call link");
      });

    return () => {
      cancelled = true;
      clearTimers();
      if (sessionRef.current) {
        try {
          if (sessionRef.current.state === SessionState.Established) {
            void sessionRef.current.bye();
          } else {
            void sessionRef.current.cancel();
          }
        } catch {}
      }
      if (uaRef.current) {
        void uaRef.current.stop().catch(() => {});
      }
    };
  }, [token, clearTimers]);

  const sampleStats = useCallback(async (session: Inviter) => {
    const sdh = session.sessionDescriptionHandler;
    if (!(sdh instanceof Web.SessionDescriptionHandler) || !sdh.peerConnection) return;
    const pc = sdh.peerConnection;
    try {
      const report = await pc.getStats();
      let txP = 0;
      let txB = 0;
      let rxP = 0;
      let rxB = 0;
      let lost = 0;
      let rttMs: number | null = null;
      let codec = "-";
      const codecs = new Map<string, string>();
      report.forEach((s) => {
        if (s.type === "codec") {
          const cs = s as RTCStats & { mimeType?: string };
          if (cs.mimeType) codecs.set(s.id, cs.mimeType);
        }
      });
      report.forEach((s) => {
        if (s.type === "outbound-rtp") {
          const o = s as RTCStats & { kind?: string; packetsSent?: number; bytesSent?: number; codecId?: string };
          if (o.kind === "audio") {
            txP += o.packetsSent ?? 0;
            txB += o.bytesSent ?? 0;
            if (codec === "-" && o.codecId && codecs.has(o.codecId)) codec = codecs.get(o.codecId) ?? "-";
          }
        } else if (s.type === "inbound-rtp") {
          const i = s as RTCStats & { kind?: string; packetsReceived?: number; bytesReceived?: number; packetsLost?: number; codecId?: string };
          if (i.kind === "audio") {
            rxP += i.packetsReceived ?? 0;
            rxB += i.bytesReceived ?? 0;
            lost += i.packetsLost ?? 0;
            if (codec === "-" && i.codecId && codecs.has(i.codecId)) codec = codecs.get(i.codecId) ?? "-";
          }
        } else if (s.type === "candidate-pair") {
          const cp = s as RTCStats & { selected?: boolean; state?: string; nominated?: boolean; currentRoundTripTime?: number };
          if ((cp.selected || (cp.state === "succeeded" && cp.nominated)) && typeof cp.currentRoundTripTime === "number") {
            rttMs = Math.round(cp.currentRoundTripTime * 1000 * 10) / 10;
          }
        }
      });
      const total = rxP + lost;
      setTelemetry({
        iceConnectionState: pc.iceConnectionState,
        codec,
        rttMs,
        packetsSent: txP,
        packetsReceived: rxP,
        bytesSent: txB,
        bytesReceived: rxB,
        packetLossPct: total > 0 ? Math.round((lost / total) * 10000) / 100 : 0,
      });
    } catch {}
  }, []);

  const handleAnswer = async () => {
    setErrorMsg(null);
    setPhase("CONNECTING");
    setStatusText("Requesting microphone & connecting securely…");
    try {
      // Prompt microphone immediately inside the user tap gesture
      const micStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      micStream.getTracks().forEach((t) => t.stop());

      const host = window.location.hostname || "localhost";
      const acceptRes = await fetch(`/api/v1/guest-links/${encodeURIComponent(token)}/accept`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host }),
      });
      if (acceptRes.status === 410 || acceptRes.status === 404) {
        setPhase("EXPIRED");
        setStatusText("This one-time call link has expired.");
        return;
      }
      if (!acceptRes.ok) {
        throw new Error(`Unable to join call (HTTP ${acceptRes.status})`);
      }
      const creds = (await acceptRes.json()) as GuestLinkAccepted;
      setGuestSipUser(creds.sip_username);

      const uri = UserAgent.makeURI(creds.sip_uri);
      const targetUri = UserAgent.makeURI(`sip:${creds.target_account}@${creds.sip_domain}`);
      if (!uri || !targetUri) throw new Error("Invalid ephemeral SIP URI");

      const ua = new UserAgent({
        uri,
        transportOptions: { server: creds.wss_url, keepAliveInterval: 20 },
        authorizationUsername: creds.sip_username,
        authorizationPassword: creds.sip_password,
        displayName: "Web Guest",
        logLevel: "warn",
        sessionDescriptionHandlerFactoryOptions: {
          peerConnectionConfiguration: { iceServers: creds.ice_servers },
          iceGatheringTimeout: 3000,
        },
      });
      uaRef.current = ua;

      const registerer = new Registerer(ua, { expires: 120 });
      await ua.start();
      await new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => reject(new Error("Guest WSS registration timeout")), 15000);
        registerer.stateChange.addListener((st) => {
          if (st === RegistererState.Registered) {
            window.clearTimeout(timer);
            resolve();
          }
        });
        registerer.register().catch((e) => {
          window.clearTimeout(timer);
          reject(e);
        });
      });

      setPhase("RINGING");
      setStatusText(`Ringing ${creds.caller_cli}…`);

      const inviter = new Inviter(ua, targetUri, {
        sessionDescriptionHandlerOptions: { constraints: { audio: true, video: false } },
      });
      sessionRef.current = inviter;

      inviter.stateChange.addListener((state) => {
        if (state === SessionState.Established) {
          setPhase("ESTABLISHED");
          setStatusText(`Connected with ${creds.caller_cli}`);
          const sdh = inviter.sessionDescriptionHandler;
          if (sdh instanceof Web.SessionDescriptionHandler && audioRef.current) {
            audioRef.current.srcObject = sdh.remoteMediaStream;
            audioRef.current.play().catch(() => {});
          }
          clearTimers();
          const startedAt = Date.now();
          durTimerRef.current = window.setInterval(() => {
            setCallDurationSec(Math.floor((Date.now() - startedAt) / 1000));
          }, 1000);
          void sampleStats(inviter);
          statsTimerRef.current = window.setInterval(() => void sampleStats(inviter), 800);
        } else if (state === SessionState.Terminated) {
          clearTimers();
          void markCompleted();
          setPhase("EXPIRED");
          setStatusText("This one-time call link has expired.");
          void ua.stop().catch(() => {});
        }
      });

      await inviter.invite();
    } catch (err) {
      clearTimers();
      setPhase("ERROR");
      setErrorMsg(err instanceof Error ? err.message : "Could not connect voice call");
    }
  };

  const handleToggleMute = () => {
    const sdh = sessionRef.current?.sessionDescriptionHandler;
    if (!(sdh instanceof Web.SessionDescriptionHandler)) return;
    const next = !isMuted;
    sdh.peerConnection?.getSenders().forEach((sender) => {
      if (sender.track?.kind === "audio") sender.track.enabled = !next;
    });
    setIsMuted(next);
  };

  const handleHangup = async () => {
    const s = sessionRef.current;
    if (s) {
      if (s.state === SessionState.Established) {
        await s.bye().catch(() => {});
      } else {
        await s.cancel().catch(() => {});
      }
    }
    await markCompleted();
    setPhase("EXPIRED");
    setStatusText("This one-time call link has expired.");
  };

  const mm = Math.floor(callDurationSec / 60).toString().padStart(2, "0");
  const ss = (callDurationSec % 60).toString().padStart(2, "0");

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center p-5">
      <audio ref={audioRef} autoPlay playsInline className="hidden" />
      <main className="w-full max-w-md bg-white border border-slate-200 rounded-3xl p-7 shadow-sm space-y-6">
        <div className="flex items-center justify-between">
          <div className="inline-flex items-center gap-2 text-xs font-semibold text-emerald-700 bg-emerald-50 border border-emerald-200 px-3 py-1 rounded-full">
            <ShieldCheck className="w-3.5 h-3.5" />
            Free Encrypted Call · ₹0
          </div>
          <span className="text-[11px] font-mono text-slate-400">No App Needed</span>
        </div>

        {phase === "EXPIRED" ? (
          <div data-testid="guest-expired" className="text-center py-6 space-y-3">
            <div className="w-14 h-14 mx-auto rounded-full bg-slate-100 text-slate-500 flex items-center justify-center">
              <PhoneOff className="w-6 h-6" />
            </div>
            <h1 className="text-lg font-semibold text-slate-900">
              This one-time call link has expired.
            </h1>
            <p className="text-xs text-slate-500">
              Ask the caller to share a new 1-tap link if you need to reconnect.
            </p>
          </div>
        ) : phase === "LOADING" ? (
          <div className="text-center py-10 text-sm text-slate-500">Checking call link…</div>
        ) : (
          <div className="space-y-6">
            <div className="text-center space-y-1.5">
              <p className="text-xs uppercase tracking-wider font-medium text-slate-500">
                {phase === "ESTABLISHED"
                  ? "Connected"
                  : phase === "RINGING" || phase === "CONNECTING"
                  ? "Connecting"
                  : "Incoming Free Voice Call from"}
              </p>
              <h1 className="text-2xl font-bold text-slate-900 tabular-nums">
                {linkInfo?.caller_cli ?? "Caller"}
              </h1>
              {linkInfo?.creator_display_name && (
                <p className="text-xs text-slate-500">{linkInfo.creator_display_name}</p>
              )}
              {phase === "ESTABLISHED" && (
                <p className="text-lg font-mono font-semibold text-emerald-700 tabular-nums pt-1">
                  {mm}:{ss}
                </p>
              )}
            </div>

            {errorMsg && (
              <div role="alert" className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded-xl px-3.5 py-2.5">
                {errorMsg}
              </div>
            )}

            {phase === "READY" || phase === "ERROR" ? (
              <button
                type="button"
                data-testid="guest-answer-btn"
                onClick={() => void handleAnswer()}
                className="w-full py-4 rounded-2xl bg-emerald-600 hover:bg-emerald-700 active:bg-emerald-800 text-white text-base font-semibold flex items-center justify-center gap-2.5 shadow-sm transition"
              >
                <Phone className="w-5 h-5" />
                Answer Call
              </button>
            ) : (
              <div className="flex gap-3">
                <button
                  type="button"
                  onClick={handleToggleMute}
                  disabled={phase !== "ESTABLISHED"}
                  className={`flex-1 py-3.5 rounded-2xl text-sm font-semibold border flex items-center justify-center gap-2 disabled:opacity-50 ${
                    isMuted
                      ? "bg-slate-900 text-white border-slate-900"
                      : "bg-white text-slate-800 border-slate-300 hover:bg-slate-50"
                  }`}
                >
                  {isMuted ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
                  {isMuted ? "Unmute" : "Mute"}
                </button>
                <button
                  type="button"
                  data-testid="guest-hangup-btn"
                  onClick={() => void handleHangup()}
                  className="flex-1 py-3.5 rounded-2xl bg-rose-600 hover:bg-rose-700 text-white text-sm font-semibold flex items-center justify-center gap-2"
                >
                  <PhoneOff className="w-4 h-4" />
                  Hangup
                </button>
              </div>
            )}

            <div className="bg-slate-50 border border-slate-200 rounded-2xl p-4 space-y-2">
              <div className="flex items-center justify-between text-xs text-slate-600">
                <span className="inline-flex items-center gap-1.5 font-medium">
                  <Activity className="w-3.5 h-3.5 text-blue-600" /> Audio Telemetry
                </span>
                <span className="font-mono text-[11px]">{phase}</span>
              </div>
              <div className="grid grid-cols-3 gap-2 text-center pt-1">
                <div className="bg-white border border-slate-200/80 rounded-xl p-2">
                  <p className="text-[10px] uppercase text-slate-400">ICE</p>
                  <p data-testid="guest-ice" className="text-xs font-semibold text-slate-900 truncate">
                    {telemetry.iceConnectionState}
                  </p>
                </div>
                <div className="bg-white border border-slate-200/80 rounded-xl p-2">
                  <p className="text-[10px] uppercase text-slate-400">Codec</p>
                  <p data-testid="guest-codec" className="text-xs font-semibold text-slate-900 truncate">
                    {telemetry.codec}
                  </p>
                </div>
                <div className="bg-white border border-slate-200/80 rounded-xl p-2">
                  <p className="text-[10px] uppercase text-slate-400">RTT</p>
                  <p data-testid="guest-rtt" className="text-xs font-semibold text-slate-900 tabular-nums">
                    {telemetry.rttMs !== null ? `${telemetry.rttMs} ms` : "-"}
                  </p>
                </div>
              </div>
              <p className="text-[11px] font-mono text-slate-500 text-center tabular-nums">
                TX {telemetry.packetsSent} pkts · RX {telemetry.packetsReceived} pkts
              </p>
            </div>

            <p className="text-[11px] text-center text-slate-400">{statusText}</p>
          </div>
        )}
      </main>
    </div>
  );
}
