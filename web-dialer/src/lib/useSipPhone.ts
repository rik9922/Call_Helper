"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Invitation,
  Inviter,
  Registerer,
  RegistererState,
  Session,
  SessionState,
  UserAgent,
  Web,
} from "sip.js";
import {
  EMPTY_TELEMETRY,
  type CallPhase,
  type IcePolicyMode,
  type RegistrationStatus,
  type SipCredentials,
  type WebRtcTelemetry,
} from "./types";

const ICE_POLICY_STORAGE_KEY = "callhelper_ice_policy";

declare global {
  interface Window {
    __CALLHELPER_WEBRTC__?: {
      registrationStatus: RegistrationStatus;
      callPhase: CallPhase;
      callId: string;
      remoteParty: string;
      iceTransportPolicy: IcePolicyMode;
      telemetry: WebRtcTelemetry;
      wssUrl: string;
    };
  }
}

export interface SipPhoneApi {
  registrationStatus: RegistrationStatus;
  registrationError: string | null;
  wssUrl: string;
  iceServers: RTCIceServer[];
  iceTransportPolicy: IcePolicyMode;
  setIceTransportPolicy: (mode: IcePolicyMode) => void;
  callPhase: CallPhase;
  callId: string;
  remoteParty: string;
  callDurationSec: number;
  isMuted: boolean;
  isHeld: boolean;
  lastEvent: string;
  telemetry: WebRtcTelemetry;
  setRemoteAudioEl?: (el: HTMLAudioElement | null) => void;
  placeCall: (target: string, activeCli: string) => Promise<void>;
  answerCall: () => Promise<void>;
  rejectCall: () => Promise<void>;
  hangup: () => Promise<void>;
  toggleMute: () => void;
  toggleHold: () => Promise<void>;
  sendDtmf: (tone: string) => void;
  triggerIceRestart: () => Promise<void>;
  reconnectWs: () => Promise<void>;
}

function getSdh(session: Session | null): Web.SessionDescriptionHandler | null {
  if (!session) return null;
  const sdh = session.sessionDescriptionHandler;
  if (sdh && sdh instanceof Web.SessionDescriptionHandler) {
    return sdh;
  }
  return null;
}

export function useSipPhone(
  credentials: SipCredentials | null,
  externalAudioRef?: React.RefObject<HTMLAudioElement | null>
): SipPhoneApi {
  const [registrationStatus, setRegistrationStatus] = useState<RegistrationStatus>("DISCONNECTED");
  const [registrationError, setRegistrationError] = useState<string | null>(null);
  const [callPhase, setCallPhase] = useState<CallPhase>("IDLE");
  const [callId, setCallId] = useState<string>("");
  const [remoteParty, setRemoteParty] = useState<string>("");
  const [callDurationSec, setCallDurationSec] = useState<number>(0);
  const [isMuted, setIsMuted] = useState<boolean>(false);
  const [isHeld, setIsHeld] = useState<boolean>(false);
  const [lastEvent, setLastEvent] = useState<string>("Idle");
  const [telemetry, setTelemetry] = useState<WebRtcTelemetry>(EMPTY_TELEMETRY);
  const [iceTransportPolicy, setIceTransportPolicyState] = useState<IcePolicyMode>("all");

  useEffect(() => {
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      try {
        const saved = window.localStorage.getItem(ICE_POLICY_STORAGE_KEY);
        if (saved === "relay" || saved === "all") {
          setIceTransportPolicyState(saved);
        }
      } catch {}
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const setIceTransportPolicy = useCallback((mode: IcePolicyMode) => {
    setIceTransportPolicyState(mode);
    try {
      window.localStorage.setItem(ICE_POLICY_STORAGE_KEY, mode);
    } catch {}
    setLastEvent(`ICE policy set to '${mode}'${mode === "relay" ? " (Forced Coturn TURN Relay)" : " (Direct P2P / Host)"}`);
  }, []);

  const internalAudioRef = useRef<HTMLAudioElement | null>(null);
  const remoteAudioRef = externalAudioRef ?? internalAudioRef;
  const userAgentRef = useRef<UserAgent | null>(null);
  const registererRef = useRef<Registerer | null>(null);
  const sessionRef = useRef<Session | null>(null);
  const statsTimerRef = useRef<number | null>(null);
  const callTimerRef = useRef<number | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef<number>(0);
  const shouldBeConnectedRef = useRef<boolean>(false);
  const iceRestartCountRef = useRef<number>(0);
  const reinviteInFlightRef = useRef<boolean>(false);
  const lastErrorRef = useRef<string | null>(null);

  const clearCallTimers = useCallback(() => {
    if (statsTimerRef.current !== null) {
      window.clearInterval(statsTimerRef.current);
      statsTimerRef.current = null;
    }
    if (callTimerRef.current !== null) {
      window.clearInterval(callTimerRef.current);
      callTimerRef.current = null;
    }
  }, []);

  const attachRemoteAudio = useCallback((session: Session) => {
    const sdh = getSdh(session);
    const audioEl = remoteAudioRef.current;
    if (!sdh || !audioEl) return;
    audioEl.srcObject = sdh.remoteMediaStream;
    audioEl.play().catch(() => {
      // Autoplay may be deferred until user gesture in some browsers
    });
  }, [remoteAudioRef]);

  const sampleStats = useCallback(async (session: Session) => {
    const sdh = getSdh(session);
    const pc = sdh?.peerConnection;
    if (!pc) return;

    try {
      const report = await pc.getStats();
      let candidatePairType = "-";
      let localCandidateType = "-";
      let remoteCandidateType = "-";
      let localCandidate = "-";
      let remoteCandidate = "-";
      let turnServer = "-";
      let rttMs: number | null = null;
      let jitterMs: number | null = null;
      let codec = "-";
      let bytesSent = 0;
      let bytesReceived = 0;
      let packetsSent = 0;
      let packetsReceived = 0;
      let packetsLost = 0;

      const candidates = new Map<string, RTCStats & { candidateType?: string; address?: string; ip?: string; port?: number }>();
      const codecs = new Map<string, RTCStats & { mimeType?: string }>();
      let selectedPair: (RTCStats & { localCandidateId?: string; remoteCandidateId?: string; currentRoundTripTime?: number }) | null = null;

      report.forEach((stat) => {
        if (stat.type === "local-candidate" || stat.type === "remote-candidate") {
          candidates.set(stat.id, stat as RTCStats & { candidateType?: string });
        } else if (stat.type === "codec") {
          codecs.set(stat.id, stat as RTCStats & { mimeType?: string });
        } else if (stat.type === "candidate-pair") {
          const cp = stat as RTCStats & {
            state?: string;
            nominated?: boolean;
            selected?: boolean;
            localCandidateId?: string;
            remoteCandidateId?: string;
            currentRoundTripTime?: number;
          };
          if (cp.selected || (cp.state === "succeeded" && cp.nominated)) {
            selectedPair = cp;
          }
        } else if (stat.type === "outbound-rtp") {
          const out = stat as RTCStats & { kind?: string; mediaType?: string; bytesSent?: number; packetsSent?: number; codecId?: string };
          if (out.kind === "audio" || out.mediaType === "audio") {
            bytesSent += out.bytesSent ?? 0;
            packetsSent += out.packetsSent ?? 0;
            if (codec === "-" && out.codecId && codecs.has(out.codecId)) {
              codec = codecs.get(out.codecId)?.mimeType ?? "-";
            }
          }
        } else if (stat.type === "inbound-rtp") {
          const inp = stat as RTCStats & {
            kind?: string;
            mediaType?: string;
            bytesReceived?: number;
            packetsReceived?: number;
            packetsLost?: number;
            jitter?: number;
            codecId?: string;
          };
          if (inp.kind === "audio" || inp.mediaType === "audio") {
            bytesReceived += inp.bytesReceived ?? 0;
            packetsReceived += inp.packetsReceived ?? 0;
            packetsLost += inp.packetsLost ?? 0;
            if (typeof inp.jitter === "number") {
              jitterMs = Math.round(inp.jitter * 1000 * 100) / 100;
            }
            if (codec === "-" && inp.codecId && codecs.has(inp.codecId)) {
              codec = codecs.get(inp.codecId)?.mimeType ?? "-";
            }
          }
        }
      });

      if (selectedPair) {
        const sp = selectedPair as {
          localCandidateId?: string;
          remoteCandidateId?: string;
          currentRoundTripTime?: number;
        };
        const lc = sp.localCandidateId ? candidates.get(sp.localCandidateId) : undefined;
        const rc = sp.remoteCandidateId ? candidates.get(sp.remoteCandidateId) : undefined;
        const lcUrl = (lc as (RTCStats & { url?: string }) | undefined)?.url;
        const lcRelayProto = (lc as (RTCStats & { relayProtocol?: string }) | undefined)?.relayProtocol;
        const rawLocalType = lc?.candidateType ?? "?";
        // Chromium labels TURN-relayed dual-homed Docker sockets (external-ip != relay-ip)
        // as 'prflx' while attaching `url: turn:...` / `relayProtocol: udp`. Report 'relay' accurately.
        const isTurnRelayed =
          rawLocalType === "relay" ||
          Boolean(lcRelayProto) ||
          Boolean(lcUrl && /^turns?:/i.test(lcUrl));
        const localType = isTurnRelayed ? "relay" : rawLocalType;
        const remoteType = rc?.candidateType ?? "?";
        localCandidateType = localType;
        remoteCandidateType = remoteType;
        const lAddr = lc?.address ?? lc?.ip ?? "?";
        const rAddr = rc?.address ?? rc?.ip ?? "?";
        localCandidate = `${isTurnRelayed && rawLocalType !== "relay" ? `relay(${rawLocalType})` : localType}:${lAddr}:${lc?.port ?? "?"}`;
        remoteCandidate = `${remoteType}:${rAddr}:${rc?.port ?? "?"}`;
        candidatePairType = `${localType} ↔ ${remoteType}`;
        if (lcUrl) {
          turnServer = lcUrl;
        } else if (isTurnRelayed) {
          const turnEntry = credentials?.ice_servers.find((s) =>
            (Array.isArray(s.urls) ? s.urls[0] : s.urls)?.startsWith("turn:")
          );
          turnServer = turnEntry ? (Array.isArray(turnEntry.urls) ? turnEntry.urls[0] : turnEntry.urls) : "coturn";
        }
        if (typeof sp.currentRoundTripTime === "number") {
          rttMs = Math.round(sp.currentRoundTripTime * 1000 * 10) / 10;
        }
      }

      // Resolve codec if codecs map was populated after inbound/outbound loop
      if (codec === "-") {
        report.forEach((stat) => {
          if (stat.type === "inbound-rtp" || stat.type === "outbound-rtp") {
            const rtp = stat as RTCStats & { kind?: string; codecId?: string };
            if (rtp.kind === "audio" && rtp.codecId) {
              const c = codecs.get(rtp.codecId);
              if (c?.mimeType) codec = c.mimeType;
            }
          }
        });
      }

      const totalRx = packetsReceived + packetsLost;
      const packetLossPct = totalRx > 0 ? Math.round((packetsLost / totalRx) * 10000) / 100 : 0;

      setTelemetry({
        iceConnectionState: pc.iceConnectionState,
        connectionState: pc.connectionState,
        iceGatheringState: pc.iceGatheringState,
        candidatePairType,
        localCandidateType,
        remoteCandidateType,
        localCandidate,
        remoteCandidate,
        turnServer,
        codec,
        rttMs,
        jitterMs,
        packetLossPct,
        bytesSent,
        bytesReceived,
        packetsSent,
        packetsReceived,
        packetsLost,
        iceRestartCount: iceRestartCountRef.current,
        lastUpdated: Date.now(),
      });
    } catch {
      // PeerConnection may close mid-poll
    }
  }, [credentials]);

  const triggerIceRestartInternal = useCallback(async (session: Session) => {
    const sdh = getSdh(session);
    const pc = sdh?.peerConnection;
    if (!pc || session.state !== SessionState.Established || reinviteInFlightRef.current) return;
    reinviteInFlightRef.current = true;
    iceRestartCountRef.current += 1;
    setLastEvent(`ICE restart triggered (#${iceRestartCountRef.current})`);
    try {
      pc.restartIce();
      session.sessionDescriptionHandlerOptionsReInvite = {
        constraints: { audio: true, video: false },
        offerOptions: { iceRestart: true },
      } as Web.SessionDescriptionHandlerOptions;
      await session.invite();
      setLastEvent(`ICE restart re-INVITE sent (#${iceRestartCountRef.current})`);
    } catch (err) {
      setLastEvent(`ICE restart error: ${err instanceof Error ? err.message : "unknown"}`);
    } finally {
      reinviteInFlightRef.current = false;
    }
  }, []);

  const bindSession = useCallback(
    (session: Session, party: string, initialPhase: CallPhase) => {
      sessionRef.current = session;
      setRemoteParty(party);
      const reqCallId =
        session instanceof Inviter || session instanceof Invitation
          ? session.request?.callId ?? ""
          : "";
      setCallId(reqCallId || session.dialog?.callId || "");
      setCallPhase(initialPhase);
      setIsMuted(false);
      setIsHeld(false);
      setCallDurationSec(0);
      iceRestartCountRef.current = 0;
      reinviteInFlightRef.current = false;

      session.stateChange.addListener((state) => {
        if (state === SessionState.Establishing) {
          setLastEvent("Negotiating SDP / ICE…");
          if (initialPhase === "OUTGOING") setCallPhase("OUTGOING");
        } else if (state === SessionState.Established) {
          setCallPhase("ESTABLISHED");
          setLastEvent(`Connected with ${party}`);
          attachRemoteAudio(session);
          clearCallTimers();

          const startedAt = Date.now();
          callTimerRef.current = window.setInterval(() => {
            setCallDurationSec(Math.floor((Date.now() - startedAt) / 1000));
          }, 1000);

          void sampleStats(session);
          statsTimerRef.current = window.setInterval(() => {
            void sampleStats(session);
          }, 1000);

          // Automatically trigger ICE restart on transient ICE disconnect
          const pc = getSdh(session)?.peerConnection;
          if (pc) {
            pc.addEventListener("iceconnectionstatechange", () => {
              if (pc.iceConnectionState === "disconnected" || pc.iceConnectionState === "failed") {
                setLastEvent(`ICE ${pc.iceConnectionState} — attempting restartIce()`);
                void triggerIceRestartInternal(session);
              }
            });
          }
        } else if (state === SessionState.Terminated) {
          clearCallTimers();
          if (remoteAudioRef.current) {
            remoteAudioRef.current.srcObject = null;
          }
          sessionRef.current = null;
          setCallPhase("IDLE");
          setCallId("");
          setRemoteParty("");
          setIsMuted(false);
          setIsHeld(false);
          setLastEvent(lastErrorRef.current ?? "Call ended");
          lastErrorRef.current = null;
          setTelemetry((prev) => ({
            ...prev,
            iceConnectionState: "closed",
            connectionState: "closed",
            lastUpdated: Date.now(),
          }));
        }
      });
    },
    [attachRemoteAudio, clearCallTimers, remoteAudioRef, sampleStats, triggerIceRestartInternal]
  );

  // Mirror state snapshot to window for Playwright E2E inspection
  useEffect(() => {
    window.__CALLHELPER_WEBRTC__ = {
      registrationStatus,
      callPhase,
      callId,
      remoteParty,
      iceTransportPolicy,
      telemetry,
      wssUrl: credentials?.wss_url ?? "",
    };
  }, [registrationStatus, callPhase, callId, remoteParty, iceTransportPolicy, telemetry, credentials]);

  useEffect(() => {
    if (!credentials) {
      return;
    }

    const uri = UserAgent.makeURI(credentials.sip_uri);
    if (!uri) {
      queueMicrotask(() => {
        setRegistrationStatus("ERROR");
        setRegistrationError("Invalid SIP URI");
      });
      return;
    }

    shouldBeConnectedRef.current = true;
    reconnectAttemptRef.current = 0;
    queueMicrotask(() => {
      setRegistrationStatus("CONNECTING");
      setRegistrationError(null);
    });

    const ua = new UserAgent({
      uri,
      transportOptions: {
        server: credentials.wss_url,
        keepAliveInterval: 20,
      },
      authorizationUsername: credentials.sip_username,
      authorizationPassword: credentials.sip_password,
      displayName: `User ${credentials.sip_username}`,
      logLevel: "warn",
      sessionDescriptionHandlerFactoryOptions: {
        peerConnectionConfiguration: {
          iceServers: credentials.ice_servers,
          iceTransportPolicy,
        },
        iceGatheringTimeout: 4000,
      },
    });

    const registerer = new Registerer(ua, { expires: 300 });
    userAgentRef.current = ua;
    registererRef.current = registerer;

    const scheduleReconnect = () => {
      if (!shouldBeConnectedRef.current || reconnectTimerRef.current !== null) return;
      const attempt = reconnectAttemptRef.current + 1;
      if (attempt > 10) {
        setRegistrationStatus("ERROR");
        setRegistrationError("WebSocket reconnection exhausted");
        return;
      }
      reconnectAttemptRef.current = attempt;
      const delayMs = Math.min(1000 * Math.pow(2, attempt - 1), 8000);
      setRegistrationStatus("RECONNECTING");
      setLastEvent(`Wi-Fi/WSS lost — reconnecting in ${Math.round(delayMs / 1000)}s (#${attempt})`);

      reconnectTimerRef.current = window.setTimeout(() => {
        reconnectTimerRef.current = null;
        ua.reconnect()
          .then(() => {
            reconnectAttemptRef.current = 0;
            return registerer.register();
          })
          .then(() => {
            if (sessionRef.current && sessionRef.current.state === SessionState.Established) {
              void triggerIceRestartInternal(sessionRef.current);
            }
          })
          .catch(() => {
            scheduleReconnect();
          });
      }, delayMs);
    };

    registerer.stateChange.addListener((state) => {
      if (state === RegistererState.Registered) {
        setRegistrationStatus("REGISTERED");
        setRegistrationError(null);
        setLastEvent(`Registered ${credentials.sip_username} over WSS`);
      } else if (state === RegistererState.Unregistered) {
        if (shouldBeConnectedRef.current) {
          setRegistrationStatus("DISCONNECTED");
        }
      }
    });

    ua.delegate = {
      onInvite(invitation: Invitation) {
        if (sessionRef.current) {
          void invitation.reject({ statusCode: 486 });
          return;
        }
        const fromUser =
          invitation.remoteIdentity.displayName ||
          invitation.remoteIdentity.uri.user ||
          "Unknown";
        bindSession(invitation, fromUser, "INCOMING");
        setLastEvent(`Incoming call from ${fromUser}`);
      },
      onConnect() {
        reconnectAttemptRef.current = 0;
        setLastEvent(`WSS connected (${credentials.wss_url})`);
      },
      onDisconnect(err) {
        if (err && shouldBeConnectedRef.current) {
          scheduleReconnect();
        }
      },
    };

    const handleOnline = () => {
      if (!shouldBeConnectedRef.current) return;
      setLastEvent("Network online — refreshing WSS & ICE");
      ua.reconnect()
        .then(() => registerer.register())
        .then(() => {
          if (sessionRef.current && sessionRef.current.state === SessionState.Established) {
            void triggerIceRestartInternal(sessionRef.current);
          }
        })
        .catch(() => scheduleReconnect());
    };

    window.addEventListener("online", handleOnline);

    ua.start()
      .then(() => registerer.register())
      .catch((err: unknown) => {
        setRegistrationStatus("ERROR");
        const msg = err instanceof Error ? err.message : "Failed to connect over WSS";
        setRegistrationError(msg);
        setLastEvent(`WSS error: ${msg}`);
      });

    return () => {
      shouldBeConnectedRef.current = false;
      window.removeEventListener("online", handleOnline);
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      clearCallTimers();
      if (sessionRef.current) {
        try {
          if (sessionRef.current.state === SessionState.Established) {
            void sessionRef.current.bye();
          }
        } catch {
          // Ignore teardown errors
        }
        sessionRef.current = null;
      }
      void registerer.unregister().catch(() => {});
      void ua.stop().catch(() => {});
      userAgentRef.current = null;
      registererRef.current = null;
    };
  }, [credentials, iceTransportPolicy, bindSession, clearCallTimers, triggerIceRestartInternal]);

  const placeCall = useCallback(
    async (target: string, activeCli: string) => {
      const ua = userAgentRef.current;
      if (!ua || !credentials) {
        throw new Error("SIP client is not registered yet");
      }
      const cleanTarget = target.trim().replace(/[\s\-()]/g, "");
      const targetUri = UserAgent.makeURI(`sip:${cleanTarget}@${credentials.sip_domain}`);
      if (!targetUri) {
        throw new Error(`Invalid SIP target: ${cleanTarget}`);
      }
      setTelemetry(EMPTY_TELEMETRY);
      const inviter = new Inviter(ua, targetUri, {
        extraHeaders: activeCli ? [`X-Caller-ID: ${activeCli}`] : [],
        sessionDescriptionHandlerOptions: {
          constraints: { audio: true, video: false },
        },
      });
      lastErrorRef.current = null;
      bindSession(inviter, cleanTarget, "OUTGOING");
      setLastEvent(`Dialing ${cleanTarget} as ${activeCli}…`);
      await inviter.invite({
        requestDelegate: {
          onReject: (response) => {
            const code = response.message.statusCode;
            const reason = response.message.reasonPhrase || "Rejected";
            const msg =
              code === 404
                ? `SIP 404 Not Found: '${cleanTarget}' is not a local lab route. Try 600, 1002, or +919999000001.`
                : `Call failed: SIP ${code} ${reason}`;
            lastErrorRef.current = msg;
            setLastEvent(msg);
          },
        },
      });
    },
    [credentials, bindSession]
  );

  const answerCall = useCallback(async () => {
    const session = sessionRef.current;
    if (!(session instanceof Invitation) || session.state !== SessionState.Initial) return;
    setLastEvent("Answering call…");
    await session.accept({
      sessionDescriptionHandlerOptions: {
        constraints: { audio: true, video: false },
      },
    });
  }, []);

  const rejectCall = useCallback(async () => {
    const session = sessionRef.current;
    if (!(session instanceof Invitation)) return;
    await session.reject();
  }, []);

  const hangup = useCallback(async () => {
    const session = sessionRef.current;
    if (!session) return;
    switch (session.state) {
      case SessionState.Initial:
      case SessionState.Establishing:
        if (session instanceof Inviter) {
          await session.cancel();
        } else if (session instanceof Invitation) {
          await session.reject();
        }
        break;
      case SessionState.Established:
        await session.bye();
        break;
      default:
        break;
    }
  }, []);

  const toggleMute = useCallback(() => {
    const sdh = getSdh(sessionRef.current);
    if (!sdh) return;
    setIsMuted((prev) => {
      const next = !prev;
      sdh.enableSenderTracks(!next);
      setLastEvent(next ? "Microphone muted" : "Microphone unmuted");
      return next;
    });
  }, []);

  const toggleHold = useCallback(async () => {
    const session = sessionRef.current;
    if (!session || session.state !== SessionState.Established) return;
    const nextHold = !isHeld;
    const sdhOptions: Web.SessionDescriptionHandlerOptions = {
      hold: nextHold,
      constraints: { audio: true, video: false },
    };
    session.sessionDescriptionHandlerOptionsReInvite = sdhOptions;
    await session.invite({
      requestDelegate: {
        onAccept: () => {
          setIsHeld(nextHold);
          setLastEvent(nextHold ? "Call placed on hold" : "Call resumed");
        },
        onReject: () => {
          setLastEvent("Hold request rejected");
        },
      },
    });
  }, [isHeld]);

  const sendDtmf = useCallback((tone: string) => {
    const sdh = getSdh(sessionRef.current);
    if (sdh && sessionRef.current?.state === SessionState.Established) {
      sdh.sendDtmf(tone);
      setLastEvent(`Sent DTMF ${tone}`);
    }
  }, []);

  const triggerIceRestart = useCallback(async () => {
    if (!sessionRef.current || sessionRef.current.state !== SessionState.Established) {
      setLastEvent("No active call to restart ICE on");
      return;
    }
    await triggerIceRestartInternal(sessionRef.current);
  }, [triggerIceRestartInternal]);

  const reconnectWs = useCallback(async () => {
    const ua = userAgentRef.current;
    const reg = registererRef.current;
    if (!ua || !reg) return;
    setRegistrationStatus("RECONNECTING");
    setLastEvent("Manual WSS reconnect triggered…");
    await ua.reconnect();
    await reg.register();
    if (sessionRef.current && sessionRef.current.state === SessionState.Established) {
      await triggerIceRestartInternal(sessionRef.current);
    }
  }, [triggerIceRestartInternal]);

  const effectiveRegistrationStatus: RegistrationStatus = credentials ? registrationStatus : "DISCONNECTED";

  return {
    registrationStatus: effectiveRegistrationStatus,
    registrationError: credentials ? registrationError : null,
    wssUrl: credentials?.wss_url ?? "",
    iceServers: credentials?.ice_servers ?? [],
    iceTransportPolicy,
    setIceTransportPolicy,
    callPhase,
    callId,
    remoteParty,
    callDurationSec,
    isMuted,
    isHeld,
    lastEvent,
    telemetry,
    placeCall,
    answerCall,
    rejectCall,
    hangup,
    toggleMute,
    toggleHold,
    sendDtmf,
    triggerIceRestart,
    reconnectWs,
  };
}
