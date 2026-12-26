"use client";

import { useEffect, useState } from "react";
import { Globe, Plus, RefreshCw, Shield, Wifi } from "lucide-react";
import { api } from "@/lib/api";
import type { EnumRecord } from "@/lib/types";
import type { SipPhoneApi } from "@/lib/useSipPhone";

interface NetworkLabViewProps {
  phone: SipPhoneApi;
}

export function NetworkLabView({ phone }: NetworkLabViewProps) {
  const [apiStatus, setApiStatus] = useState<string>("checking…");
  const [enumRecords, setEnumRecords] = useState<EnumRecord[]>([]);
  const [enumNum, setEnumNum] = useState("");
  const [enumUri, setEnumUri] = useState("");
  const [notice, setNotice] = useState<string | null>(null);

  const loadLab = async () => {
    try {
      const h = await api.health();
      setApiStatus(h.status);
    } catch {
      setApiStatus("unreachable");
    }
    try {
      setEnumRecords(await api.getEnum());
    } catch {
      // Ignore
    }
  };

  useEffect(() => {
    let cancelled = false;
    api
      .health()
      .then((h) => {
        if (!cancelled) setApiStatus(h.status);
      })
      .catch(() => {
        if (!cancelled) setApiStatus("unreachable");
      });
    api
      .getEnum()
      .then((rows) => {
        if (!cancelled) setEnumRecords(rows);
      })
      .catch(() => {
        // Ignore transient error
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleAddEnum = async (e: React.FormEvent) => {
    e.preventDefault();
    setNotice(null);
    try {
      const saved = await api.upsertEnum({
        number: enumNum.trim(),
        sip_uri: enumUri.trim(),
        owner_type: "peered_voip",
        description: "Added from Network Lab",
      });
      setNotice(`Saved ENUM route ${saved.number_e164} → ${saved.sip_uri}`);
      setEnumNum("");
      setEnumUri("");
      await loadLab();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to save ENUM entry");
    }
  };

  return (
    <div className="space-y-6">
      <section className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="bg-white border border-slate-200 rounded-2xl p-5 shadow-xs">
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
            <Wifi className="w-3.5 h-3.5 text-blue-600" /> SIP WebSocket (WSS)
          </p>
          <p className="mt-1.5 text-lg font-semibold text-slate-900">{phone.registrationStatus}</p>
          <p className="mt-1 text-xs font-mono text-slate-500 truncate">{phone.wssUrl || "-"}</p>
        </div>

        <div className="bg-white border border-slate-200 rounded-2xl p-5 shadow-xs">
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
            <Shield className="w-3.5 h-3.5 text-emerald-600" /> Control API
          </p>
          <p className="mt-1.5 text-lg font-semibold text-slate-900">{apiStatus}</p>
          <p className="mt-1 text-xs text-slate-500">Proxied over HTTPS (zero mixed content)</p>
        </div>

        <div className="bg-white border border-slate-200 rounded-2xl p-5 shadow-xs">
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
            <Globe className="w-3.5 h-3.5 text-indigo-600" /> ICE Servers (Coturn)
          </p>
          <p className="mt-1.5 text-lg font-semibold text-slate-900 tabular-nums">{phone.iceServers.length} configured</p>
          <p className="mt-1 text-xs font-mono text-slate-500 truncate">
            {phone.iceServers.map((s) => (Array.isArray(s.urls) ? s.urls[0] : s.urls)).join(", ") || "-"}
          </p>
        </div>
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">ICE Transport Policy (Strict-NAT / TURN Simulator)</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Switch to <strong>relay</strong> to simulate a strict symmetric NAT firewall where direct UDP is blocked and all RTP must traverse Coturn.
            </p>
          </div>
          <div className="inline-flex rounded-xl border border-slate-200 bg-slate-100 p-1">
            <button
              type="button"
              data-testid="ice-policy-all"
              onClick={() => phone.setIceTransportPolicy("all")}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition ${
                phone.iceTransportPolicy === "all"
                  ? "bg-white text-slate-900 shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              all (Direct P2P / Host)
            </button>
            <button
              type="button"
              data-testid="ice-policy-relay"
              onClick={() => phone.setIceTransportPolicy("relay")}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition ${
                phone.iceTransportPolicy === "relay"
                  ? "bg-indigo-600 text-white shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              relay (Force Coturn TURN)
            </button>
          </div>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-4 text-xs">
          <div className="bg-slate-50 border border-slate-200/80 rounded-xl p-3">
            <p className="text-[11px] uppercase tracking-wider text-slate-500 font-medium">Active Policy</p>
            <p data-testid="lab-ice-policy" className="mt-1 font-mono font-semibold text-slate-900">{phone.iceTransportPolicy}</p>
          </div>
          <div className="bg-slate-50 border border-slate-200/80 rounded-xl p-3">
            <p className="text-[11px] uppercase tracking-wider text-slate-500 font-medium">Selected Candidate Type</p>
            <p data-testid="lab-candidate-types" className="mt-1 font-mono font-semibold text-slate-900">
              {phone.telemetry.localCandidateType} ↔ {phone.telemetry.remoteCandidateType}
            </p>
          </div>
          <div className="bg-slate-50 border border-slate-200/80 rounded-xl p-3">
            <p className="text-[11px] uppercase tracking-wider text-slate-500 font-medium">Coturn Server</p>
            <p data-testid="lab-turn-server" className="mt-1 font-mono text-[11px] text-slate-800 truncate">
              {phone.telemetry.turnServer !== "-"
                ? phone.telemetry.turnServer
                : phone.iceServers
                    .map((s) => (Array.isArray(s.urls) ? s.urls[0] : s.urls))
                    .find((u) => u?.startsWith("turn:")) || "-"}
            </p>
          </div>
        </div>
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <h2 className="text-sm font-semibold text-slate-900 mb-2">Wi-Fi Resilience Simulator</h2>
        <p className="text-xs text-slate-500 mb-4">
          Test automatic recovery on brief Wi-Fi drops. Restarting ICE keeps the active call alive while re-gathering candidates.
        </p>
        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            onClick={() => void phone.triggerIceRestart()}
            className="px-4 py-2 text-sm font-medium bg-blue-600 hover:bg-blue-700 text-white rounded-lg flex items-center gap-2"
          >
            <RefreshCw className="w-4 h-4" /> Trigger ICE Restart
          </button>
          <button
            type="button"
            onClick={() => void phone.reconnectWs()}
            className="px-4 py-2 text-sm font-medium border border-slate-300 hover:bg-slate-50 text-slate-700 rounded-lg flex items-center gap-2"
          >
            <Wifi className="w-4 h-4" /> Reconnect WebSocket
          </button>
        </div>
        <p className="mt-3 text-xs text-slate-600">Last event: <code className="font-mono">{phone.lastEvent}</code></p>
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
          <h2 className="text-sm font-semibold text-slate-900">Private ENUM / Peered IP Registry (Read-Only)</h2>
          <span className="text-[11px] font-medium text-slate-500 bg-slate-100 px-2.5 py-0.5 rounded-full">
            Writes require X-Internal-Token
          </span>
        </div>
        <form onSubmit={handleAddEnum} className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-4">
          <input
            type="text"
            required
            value={enumNum}
            onChange={(e) => setEnumNum(e.target.value)}
            placeholder="+919800000099"
            className="px-3.5 py-2 text-sm bg-slate-50 border border-slate-200 rounded-lg font-mono"
          />
          <input
            type="text"
            required
            value={enumUri}
            onChange={(e) => setEnumUri(e.target.value)}
            placeholder="sip:peer@voip.local"
            className="px-3.5 py-2 text-sm bg-slate-50 border border-slate-200 rounded-lg font-mono"
          />
          <button
            type="submit"
            className="px-4 py-2 text-sm font-medium bg-slate-900 hover:bg-slate-800 text-white rounded-lg flex items-center justify-center gap-1.5"
          >
            <Plus className="w-4 h-4" /> Add Peered Route (₹0)
          </button>
        </form>
        {notice && <p className="text-xs text-emerald-700 mb-3">{notice}</p>}

        <div tabIndex={0} role="region" aria-label="Private ENUM Registry" className="table-wrapper">
          <table className="w-full text-sm text-left">
            <thead>
              <tr className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                <th className="px-4 py-2.5 rounded-tl-lg">Number</th>
                <th className="px-4 py-2.5">SIP URI</th>
                <th className="px-4 py-2.5">Type</th>
                <th className="px-4 py-2.5 rounded-tr-lg">Reachable</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {enumRecords.map((rec) => (
                <tr key={rec.id}>
                  <th scope="row" className="px-4 py-2.5 font-mono text-xs font-medium text-slate-900 tabular-nums">
                    {rec.number_e164}
                  </th>
                  <td data-label="SIP URI" className="px-4 py-2.5 font-mono text-xs text-slate-600">
                    {rec.sip_uri}
                  </td>
                  <td data-label="Type" className="px-4 py-2.5 text-xs text-slate-500">
                    {rec.owner_type}
                  </td>
                  <td data-label="Reachable" className="px-4 py-2.5">
                    <span className={`inline-flex px-2 py-0.5 text-xs rounded-full ${rec.is_reachable ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-500"}`}>
                      {rec.is_reachable ? "yes" : "no"}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
