"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { api } from "@/lib/api";
import type { PoolResponse, VirtualNumber } from "@/lib/types";

interface MyNumbersViewProps {
  numbers: VirtualNumber[];
  activeCli: string;
  onRefresh: () => Promise<void>;
  onSwitchCli: (numberId: string) => Promise<void>;
}

export function MyNumbersView({ numbers, activeCli, onRefresh, onSwitchCli }: MyNumbersViewProps) {
  const [pool, setPool] = useState<PoolResponse | null>(null);
  const [newNumber, setNewNumber] = useState("");
  const [newLabel, setNewLabel] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadPool = async () => {
    try {
      const p = await api.getPool();
      setPool(p);
    } catch {
      // Ignore transient error
    }
  };

  useEffect(() => {
    let cancelled = false;
    api
      .getPool()
      .then((p) => {
        if (!cancelled) setPool(p);
      })
      .catch(() => {
        // Ignore transient error
      });
    return () => {
      cancelled = true;
    };
  }, [numbers]);

  const handleClaim = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const claimed = await api.claimNumber({
        number: newNumber.trim() || null,
        label: newLabel.trim() || "Virtual Line",
      });
      setNewNumber("");
      setNewLabel("");
      setMessage(`Claimed ${claimed.number_e164} (${claimed.label})`);
      await onRefresh();
      await loadPool();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Claim failed");
    } finally {
      setBusy(false);
    }
  };

  const handleRelease = async (num: VirtualNumber) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await api.releaseNumber(num.id);
      setMessage(`Released ${num.number_e164} back to pool`);
      await onRefresh();
      await loadPool();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Release failed");
    } finally {
      setBusy(false);
    }
  };

  const handleReclaim = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await api.reclaimPool(1440);
      setMessage(`Reclaimed ${res.reclaimed_count} idle number(s) back to pool`);
      await onRefresh();
      await loadPool();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reclaim failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <section className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        {(["active", "available", "idle", "reclaimed"] as const).map((status) => (
          <div key={status} className="bg-white border border-slate-200 rounded-2xl p-4 shadow-xs">
            <p className="text-xs font-medium uppercase tracking-wider text-slate-500">{status} Pool</p>
            <p className="mt-1 text-2xl font-semibold text-slate-900 tabular-nums">
              {pool?.summary[status] ?? 0}
            </p>
          </div>
        ))}
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">My Virtual Numbers</h2>
            <p className="text-xs text-slate-500">Active outbound Caller ID: <code className="font-mono text-slate-800">{activeCli}</code></p>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleReclaim()}
            title="Requires X-Internal-Token admin access (blocked from browser proxy)"
            className="px-3 py-1.5 text-xs font-medium border border-slate-300 rounded-lg hover:bg-slate-50 flex items-center gap-1.5 text-slate-700"
          >
            <RefreshCw className="w-3.5 h-3.5" /> Reclaim Idle DIDs (Admin)
          </button>
        </div>

        <div tabIndex={0} role="region" aria-label="My Virtual Numbers" className="table-wrapper">
          <table className="w-full text-sm text-left">
            <thead>
              <tr className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                <th className="px-4 py-3 rounded-tl-lg">Number</th>
                <th className="px-4 py-3">Label</th>
                <th className="px-4 py-3">Type</th>
                <th className="px-4 py-3">Pool</th>
                <th className="px-4 py-3 rounded-tr-lg text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {numbers.map((num) => (
                <tr key={num.id} className="hover:bg-slate-50/60">
                  <th scope="row" className="px-4 py-3 font-mono font-medium text-slate-900 tabular-nums whitespace-nowrap">
                    {num.number_e164}
                  </th>
                  <td data-label="Label" className="px-4 py-3 text-slate-700">{num.label}</td>
                  <td data-label="Type" className="px-4 py-3 text-slate-500 text-xs">{num.number_type}</td>
                  <td data-label="Pool" className="px-4 py-3">
                    <span className="inline-flex px-2 py-0.5 text-xs font-medium rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
                      {num.pool_status}
                    </span>
                  </td>
                  <td data-label="Actions" className="px-4 py-3 text-right whitespace-nowrap">
                    {num.is_default_cli ? (
                      <span className="inline-flex items-center gap-1 text-xs font-semibold text-blue-700 bg-blue-50 border border-blue-200 px-2.5 py-1 rounded-full">
                        <CheckCircle2 className="w-3.5 h-3.5" /> Active CLI
                      </span>
                    ) : (
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void onSwitchCli(num.id)}
                          className="px-2.5 py-1 text-xs font-medium text-blue-700 border border-blue-200 rounded-lg hover:bg-blue-50"
                        >
                          Set Active
                        </button>
                        {num.number_type === "virtual_did" && (
                          <button
                            type="button"
                            aria-label={`Release ${num.number_e164}`}
                            onClick={() => void handleRelease(num)}
                            className="p-1.5 text-slate-400 hover:text-rose-600 rounded-lg hover:bg-rose-50"
                          >
                            <Trash2 className="w-4 h-4" />
                          </button>
                        )}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <h3 className="text-sm font-semibold text-slate-900 mb-3">Claim Virtual Number from Pool</h3>
        <form onSubmit={handleClaim} className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <input
            type="text"
            value={newNumber}
            onChange={(e) => setNewNumber(e.target.value)}
            placeholder="Leave blank for next pool DID"
            className="px-3.5 py-2 text-sm bg-slate-50 border border-slate-200 rounded-lg font-mono focus:outline-none focus:ring-2 focus:ring-blue-500/30"
          />
          <input
            type="text"
            value={newLabel}
            onChange={(e) => setNewLabel(e.target.value)}
            placeholder="Label (e.g. Support Line)"
            className="px-3.5 py-2 text-sm bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30"
          />
          <button
            type="submit"
            disabled={busy}
            className="px-4 py-2 text-sm font-medium bg-blue-600 hover:bg-blue-700 disabled:bg-blue-400 text-white rounded-lg flex items-center justify-center gap-1.5"
          >
            <Plus className="w-4 h-4" /> Claim Number
          </button>
        </form>
        {message && <p className="mt-3 text-xs text-emerald-700">{message}</p>}
        {error && <p className="mt-3 text-xs text-rose-700">{error}</p>}
      </section>
    </div>
  );
}
