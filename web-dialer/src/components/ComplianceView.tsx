"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Download, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { api } from "@/lib/api";
import type { ConsentRecord, ConsentType, DpdpExportBundle, Subscriber, TrunkStatus } from "@/lib/types";

const POLICY_VERSION = "2026.1";

const CONSENT_ITEMS: Array<{ type: ConsentType; title: string; description: string }> = [
  {
    type: "dpdp_data_processing",
    title: "DPDP Data Processing Notice",
    description: "Processing account identifiers, Ed25519 device keys, and call routing metadata for SIM-less Wi-Fi calling.",
  },
  {
    type: "emergency_112_disclosure",
    title: "Emergency 112 / 911 Limitation Disclosure",
    description: "Acknowledge that Wi-Fi VoIP cannot place emergency calls (112/911/100/101/102/108); use a SIM-equipped cellular phone.",
  },
  {
    type: "cdr_retention_notice",
    title: "CDR & IP Audit Retention Notice",
    description: "Acknowledge recording of signaling origin/termination IP addresses and call detail records for compliance & billing audit.",
  },
];

interface ComplianceViewProps {
  subscriber: Subscriber;
  trunkStatus: TrunkStatus | null;
}

export function ComplianceView({ subscriber, trunkStatus }: ComplianceViewProps) {
  const [consents, setConsents] = useState<ConsentRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyType, setBusyType] = useState<ConsentType | null>(null);
  const [exporting, setExporting] = useState(false);
  const [exportSummary, setExportSummary] = useState<{
    account: string;
    numbers: number;
    devices: number;
    consents: number;
    cdrs: number;
    origIpPopulated: number;
    exportedAt: string;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadConsents = useCallback(async () => {
    setLoading(true);
    try {
      const rows = await api.getConsents();
      setConsents(rows);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load consent records");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    api
      .getConsents()
      .then((rows) => {
        if (!cancelled) {
          setConsents(rows);
          setError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Failed to load consent records");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const latestByType = new Map<ConsentType, ConsentRecord>();
  for (const rec of consents) {
    if (!latestByType.has(rec.consent_type)) {
      latestByType.set(rec.consent_type, rec);
    }
  }

  const handleSetConsent = async (consentType: ConsentType, granted: boolean) => {
    setBusyType(consentType);
    setError(null);
    try {
      await api.recordConsent({ policy_version: POLICY_VERSION, consent_type: consentType, granted });
      await loadConsents();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update consent");
    } finally {
      setBusyType(null);
    }
  };

  const handleExportData = async () => {
    setExporting(true);
    setError(null);
    try {
      const bundle: DpdpExportBundle = await api.exportMyData();
      const origIpPopulated = bundle.cdrs.filter((c) => Boolean(c.orig_public_ip)).length;
      setExportSummary({
        account: bundle.subscriber.account_code,
        numbers: bundle.virtual_numbers.length,
        devices: bundle.devices.length,
        consents: bundle.consents.length,
        cdrs: bundle.cdrs.length,
        origIpPopulated,
        exportedAt: bundle.exported_at,
      });

      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `callhelper-dpdp-export-${bundle.subscriber.account_code}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to export personal data");
    } finally {
      setExporting(false);
    }
  };

  return (
    <div className="space-y-6">
      {error && (
        <div role="alert" className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded-xl px-4 py-3">
          {error}
        </div>
      )}

      {/* Card 1: Regulatory & Safety Posture */}
      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs">
        <div className="flex items-center gap-2.5 mb-4">
          <ShieldCheck className="w-5 h-5 text-blue-600" />
          <h2 className="text-sm font-semibold text-slate-900">Regulatory & Safety Posture (DoT / ₹0 Lab)</h2>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
          {[
            { label: "Zero SMS OTP", value: "Password / Ed25519", ok: true },
            { label: "No-CLIR Policy", value: "Anonymous CLI Blocked", ok: true },
            { label: "Emergency 112", value: "Blocked on Wi-Fi VoIP", ok: true },
            { label: "DEF-18 IP Audit", value: "orig / term IP Logged", ok: true },
            {
              label: "Active Trunk Mode",
              value: trunkStatus ? trunkStatus.trunk_mode : "mock",
              ok: (trunkStatus?.trunk_mode ?? "mock") === "mock",
            },
          ].map((item) => (
            <div
              key={item.label}
              className="rounded-xl border border-slate-200 bg-slate-50 p-3 flex flex-col gap-1"
            >
              <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500">{item.label}</span>
              <span
                className={`text-xs font-semibold ${
                  item.ok ? "text-emerald-700" : "text-amber-700"
                }`}
              >
                {item.value}
              </span>
            </div>
          ))}
        </div>
        <p className="mt-4 text-[11px] text-slate-500 flex items-center gap-1.5">
          <ShieldAlert className="w-3.5 h-3.5 text-amber-600 shrink-0" />
          Commercial PSTN / UL-VNO interconnect remains externally gated on Indian telecom counsel &amp; a DoT Regulatory Sandbox (G.S.R. 905(E)) order.
        </p>
      </section>

      {/* Card 2: DPDP Act 2023 Consent Ledger */}
      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs space-y-4">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">DPDP Act 2023 Consent Ledger</h2>
            <p className="text-xs text-slate-500">Policy version {POLICY_VERSION} · Account {subscriber.account_code}</p>
          </div>
          {loading && <span className="text-xs text-slate-400">Loading…</span>}
        </div>

        <div className="grid grid-cols-1 gap-3">
          {CONSENT_ITEMS.map((item) => {
            const latest = latestByType.get(item.type);
            const isGranted = latest?.granted === true;
            const busy = busyType === item.type;
            return (
              <div
                key={item.type}
                className="rounded-xl border border-slate-200 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4"
              >
                <div className="space-y-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <p className="text-sm font-semibold text-slate-900">{item.title}</p>
                    <span
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                        latest
                          ? isGranted
                            ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                            : "bg-rose-50 text-rose-700 border-rose-200"
                          : "bg-slate-100 text-slate-600 border-slate-200"
                      }`}
                    >
                      {latest ? (
                        isGranted ? (
                          <>
                            <CheckCircle2 className="w-3 h-3" /> Granted
                          </>
                        ) : (
                          <>
                            <XCircle className="w-3 h-3" /> Revoked
                          </>
                        )
                      ) : (
                        "Not recorded"
                      )}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500">{item.description}</p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    data-testid={`consent-grant-${item.type}`}
                    disabled={busy}
                    onClick={() => void handleSetConsent(item.type, true)}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 hover:bg-emerald-700 text-white disabled:opacity-50"
                  >
                    Grant
                  </button>
                  <button
                    type="button"
                    data-testid={`consent-revoke-${item.type}`}
                    disabled={busy}
                    onClick={() => void handleSetConsent(item.type, false)}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-white border border-slate-200 hover:bg-slate-50 text-slate-700 disabled:opacity-50"
                  >
                    Revoke
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        <div className="pt-2 overflow-x-auto">
          <p className="text-[11px] font-medium uppercase tracking-wider text-slate-400 mb-2">Consent Audit History</p>
          <table data-testid="consent-audit-table" className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-slate-200 text-slate-500">
                <th className="py-2 pr-3 font-medium">Type</th>
                <th className="py-2 pr-3 font-medium">Status</th>
                <th className="py-2 pr-3 font-medium">Policy</th>
                <th className="py-2 pr-3 font-medium">Observed IP</th>
                <th className="py-2 font-medium">Recorded At</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {consents.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-3 text-slate-400">
                    No consent decisions recorded yet.
                  </td>
                </tr>
              ) : (
                consents.map((rec) => (
                  <tr key={rec.id} className="text-slate-700">
                    <td className="py-2 pr-3 font-mono text-[11px]">{rec.consent_type}</td>
                    <td className="py-2 pr-3">
                      <span className={rec.granted ? "text-emerald-700 font-semibold" : "text-rose-700 font-semibold"}>
                        {rec.granted ? "GRANTED" : "REVOKED"}
                      </span>
                    </td>
                    <td className="py-2 pr-3 tabular-nums">{rec.policy_version}</td>
                    <td className="py-2 pr-3 font-mono text-[11px]">{rec.ip_address ?? "-"}</td>
                    <td className="py-2 tabular-nums">{new Date(rec.recorded_at).toLocaleString()}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Card 3: DPDP Section 11 Self-Service Data Export */}
      <section className="bg-white border border-slate-200 rounded-2xl p-6 shadow-xs space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Self-Service Data Portability (DPDP Section 11)</h2>
            <p className="text-xs text-slate-500">
              Download a portable JSON bundle strictly scoped to your account (profile without password hash, numbers, devices, masked push tokens, consents, and CDRs).
            </p>
          </div>
          <button
            type="button"
            data-testid="dpdp-export-btn"
            disabled={exporting}
            onClick={() => void handleExportData()}
            className="px-4 py-2.5 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold flex items-center gap-2 shrink-0 disabled:opacity-50"
          >
            <Download className="w-4 h-4" />
            {exporting ? "Exporting…" : "Export My Data (JSON)"}
          </button>
        </div>

        {exportSummary && (
          <div
            data-testid="dpdp-export-summary"
            className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-xs text-emerald-900 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3"
          >
            <div>
              <p className="text-[10px] uppercase tracking-wider text-emerald-700">Account</p>
              <p className="font-semibold font-mono">{exportSummary.account}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wider text-emerald-700">Numbers</p>
              <p className="font-semibold tabular-nums">{exportSummary.numbers}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wider text-emerald-700">Devices</p>
              <p className="font-semibold tabular-nums">{exportSummary.devices}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wider text-emerald-700">Consents</p>
              <p className="font-semibold tabular-nums">{exportSummary.consents}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wider text-emerald-700">CDRs</p>
              <p className="font-semibold tabular-nums">{exportSummary.cdrs}</p>
            </div>
            <div>
              <p className="text-[10px] uppercase tracking-wider text-emerald-700">With Orig IP</p>
              <p className="font-semibold tabular-nums">{exportSummary.origIpPopulated}</p>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
