"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { api } from "@/lib/api";
import type { CdrRecord, RouteDecision } from "@/lib/types";

export function HistoryView() {
  const [cdrs, setCdrs] = useState<CdrRecord[]>([]);
  const [filter, setFilter] = useState<"ALL" | RouteDecision>("ALL");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getCdrs(100, filter === "ALL" ? undefined : filter);
      setCdrs(data);
    } finally {
      setLoading(false);
    }
  }, [filter]);

  useEffect(() => {
    let cancelled = false;
    api
      .getCdrs(100, filter === "ALL" ? undefined : filter)
      .then((data) => {
        if (!cancelled) setCdrs(data);
      })
      .catch(() => {
        // Ignore transient fetch errors
      });
    return () => {
      cancelled = true;
    };
  }, [filter]);

  const totalCalls = cdrs.length;
  const freeIpCalls = cdrs.filter((c) => {
    const r = c.final_route ?? c.route_decision;
    return r === "ROUTE_FREE_IP" || r === "ROUTE_GUEST_WEB_IP";
  }).length;
  const failoverCalls = cdrs.filter((c) => (c.final_route ?? c.route_decision) === "ROUTE_FAILOVER_CARRIER").length;
  const freeRatio = totalCalls > 0 ? Math.round((freeIpCalls / totalCalls) * 100) : 0;
  const totalCost = cdrs.reduce((sum, c) => sum + c.estimated_cost_inr, 0);

  return (
    <div className="space-y-6">
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <KpiCard label="Total Calls" value={String(totalCalls)} />
        <KpiCard label="Free IP Ratio" value={`${freeRatio}%`} tone="emerald" />
        <KpiCard label="Auto-Failovers" value={String(failoverCalls)} tone="amber" />
        <KpiCard label="Simulated Spend" value={`₹${totalCost.toFixed(4)}`} tone="amber" />
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <h2 className="text-base font-semibold text-slate-900">Call History & Route Analytics</h2>
          <div className="flex flex-wrap items-center gap-2">
            {(["ALL", "ROUTE_FREE_IP", "ROUTE_GUEST_WEB_IP", "ROUTE_FAILOVER_CARRIER", "ROUTE_MOCK_CARRIER", "ROUTE_REAL_PSTN", "ROUTE_BLOCKED_PSTN"] as const).map((key) => (
              <button
                key={key}
                type="button"
                onClick={() => setFilter(key)}
                className={`px-3 py-1 text-xs font-medium rounded-full border transition ${
                  filter === key
                    ? "bg-slate-900 text-white border-slate-900"
                    : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50"
                }`}
              >
                {key === "ALL"
                  ? "All Routes"
                  : key === "ROUTE_FREE_IP"
                  ? "Free IP ₹0"
                  : key === "ROUTE_GUEST_WEB_IP"
                  ? "Guest Link ₹0"
                  : key === "ROUTE_FAILOVER_CARRIER"
                  ? "IP → Carrier Failover"
                  : key === "ROUTE_REAL_PSTN"
                  ? "Live PSTN"
                  : key === "ROUTE_BLOCKED_PSTN"
                  ? "Blocked PSTN"
                  : "Mock Carrier"}
              </button>
            ))}
            <button
              type="button"
              onClick={() => void load()}
              className="p-1.5 rounded-lg border border-slate-200 hover:bg-slate-50 text-slate-600"
              aria-label="Refresh CDRs"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>
        </div>

        <div tabIndex={0} role="region" aria-label="Call Detail Records" className="table-wrapper">
          <table className="w-full text-sm text-left">
            <thead>
              <tr className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                <th className="px-4 py-3 rounded-tl-lg">Callee</th>
                <th className="px-4 py-3">Caller CLI</th>
                <th className="px-4 py-3">Route</th>
                <th className="px-4 py-3">Failover</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Billsec</th>
                <th className="px-4 py-3">Cost (₹)</th>
                <th className="px-4 py-3 rounded-tr-lg">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {cdrs.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-400 text-sm">
                    No calls logged yet. Place a call from the Dialer tab.
                  </td>
                </tr>
              ) : (
                cdrs.map((cdr) => {
                  const finalRoute = cdr.final_route ?? cdr.route_decision;
                  const isFailover = finalRoute === "ROUTE_FAILOVER_CARRIER";
                  const isFreeIp = finalRoute === "ROUTE_FREE_IP";
                  const isGuestIp = finalRoute === "ROUTE_GUEST_WEB_IP";
                  const isBlocked = finalRoute === "ROUTE_BLOCKED_PSTN";
                  const isRealPstn = finalRoute === "ROUTE_REAL_PSTN";
                  return (
                    <tr key={cdr.id} className="hover:bg-slate-50/60">
                      <th scope="row" className="px-4 py-3 font-mono font-medium text-slate-900 tabular-nums whitespace-nowrap">
                        {cdr.callee_normalized}
                      </th>
                      <td data-label="Caller CLI" className="px-4 py-3 font-mono text-xs text-slate-600 tabular-nums">
                        {cdr.caller_cli}
                      </td>
                      <td data-label="Route" className="px-4 py-3">
                        <span
                          className={`inline-flex px-2 py-0.5 text-xs font-medium rounded-full border whitespace-nowrap ${
                            isFreeIp
                              ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                              : isGuestIp
                              ? "bg-blue-50 text-blue-700 border-blue-200"
                              : isBlocked
                              ? "bg-rose-50 text-rose-700 border-rose-200"
                              : isRealPstn
                              ? "bg-indigo-50 text-indigo-800 border-indigo-200"
                              : isFailover
                              ? "bg-orange-50 text-orange-800 border-orange-300"
                              : "bg-amber-50 text-amber-800 border-amber-200"
                          }`}
                        >
                          {cdr.ari_rescued || cdr.failover_reason?.startsWith("MIDCALL_")
                            ? "Backup line connected"
                            : isFreeIp
                            ? "Free IP ₹0"
                            : isGuestIp
                            ? "Guest Web IP ₹0"
                            : isBlocked
                            ? "Blocked (Guardrail)"
                            : isRealPstn
                            ? "Live PSTN"
                            : isFailover
                            ? "IP Offline → Auto-Switched to Carrier"
                            : "Mock Carrier"}
                        </span>
                      </td>
                      <td data-label="Failover" className="px-4 py-3 font-mono text-[11px] text-slate-600 whitespace-nowrap">
                        {cdr.ari_rescued || cdr.failover_reason?.startsWith("MIDCALL_")
                          ? `IP ${cdr.ip_billsec ?? 0}s (₹0) · Backup ${cdr.carrier_billsec ?? 0}s${cdr.rescue_ms != null ? ` · ${cdr.rescue_ms} ms` : ""}`
                          : cdr.failover_reason
                          ? `${cdr.failover_reason}${cdr.failover_ms != null ? ` (${cdr.failover_ms} ms)` : ""}`
                          : "—"}
                      </td>
                      <td data-label="Status" className="px-4 py-3 text-xs font-medium text-slate-700">
                        {cdr.disposition}
                      </td>
                      <td data-label="Billsec" className="px-4 py-3 tabular-nums text-slate-700">
                        {cdr.billsec}s
                      </td>
                      <td data-label="Cost (₹)" className="px-4 py-3 tabular-nums font-mono text-xs text-slate-900">
                        ₹{cdr.estimated_cost_inr.toFixed(4)}
                      </td>
                      <td data-label="Started" className="px-4 py-3 text-xs text-slate-500 whitespace-nowrap">
                        {new Date(cdr.started_at).toLocaleTimeString()}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

function KpiCard({ label, value, tone = "slate" }: { label: string; value: string; tone?: "slate" | "emerald" | "amber" }) {
  const color =
    tone === "emerald" ? "text-emerald-700" : tone === "amber" ? "text-amber-700" : "text-slate-900";
  return (
    <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-xs">
      <p className="text-xs font-medium uppercase tracking-wider text-slate-500">{label}</p>
      <p className={`mt-1 text-2xl font-semibold tabular-nums ${color}`}>{value}</p>
    </div>
  );
}
