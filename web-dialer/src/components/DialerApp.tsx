"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  BarChart3,
  Hash,
  LogOut,
  Network,
  Phone,
  PhoneCall,
  ShieldCheck,
} from "lucide-react";
import { api, clearSessionCookies } from "@/lib/api";
import type { SipCredentials, Subscriber, TrunkStatus, VirtualNumber } from "@/lib/types";
import { useSipPhone } from "@/lib/useSipPhone";
import { ComplianceView } from "./ComplianceView";
import { DialerView } from "./DialerView";
import { HistoryView } from "./HistoryView";
import { LoginScreen } from "./LoginScreen";
import { MyNumbersView } from "./MyNumbersView";
import { NetworkLabView } from "./NetworkLabView";

type TabId = "dialer" | "numbers" | "history" | "lab" | "compliance";

const NAV_ITEMS: Array<{ id: TabId; label: string; icon: React.ComponentType<{ className?: string }> }> = [
  { id: "dialer", label: "Dialer", icon: Phone },
  { id: "numbers", label: "My Numbers", icon: Hash },
  { id: "history", label: "Call History & Route Analytics", icon: BarChart3 },
  { id: "lab", label: "Network Lab", icon: Network },
  { id: "compliance", label: "Privacy & Compliance", icon: ShieldCheck },
];

export function DialerApp() {
  const [hydrated, setHydrated] = useState(false);
  const [subscriber, setSubscriber] = useState<Subscriber | null>(null);
  const [numbers, setNumbers] = useState<VirtualNumber[]>([]);
  const [activeCli, setActiveCli] = useState<string>("");
  const [sipCreds, setSipCreds] = useState<SipCredentials | null>(null);
  const [sipCredError, setSipCredError] = useState<string | null>(null);
  const [trunkStatus, setTrunkStatus] = useState<TrunkStatus | null>(null);
  const [activeTab, setActiveTab] = useState<TabId>("dialer");

  const remoteAudioRef = useRef<HTMLAudioElement | null>(null);
  const phone = useSipPhone(sipCreds, remoteAudioRef);

  const loadAccountData = useCallback(async (sub: Subscriber) => {
    setSubscriber(sub);
    api
      .getTrunkStatus()
      .then(setTrunkStatus)
      .catch(() => setTrunkStatus(null));
    try {
      const nums = await api.getNumbers();
      setNumbers(nums.numbers);
      setActiveCli(nums.active_cli);
    } catch {
      setNumbers([]);
      setActiveCli(sub.account_code);
    }
    try {
      const host = window.location.hostname || "localhost";
      const creds = await api.getSipCredentials(host);
      setSipCreds(creds);
      setSipCredError(null);
    } catch (err) {
      setSipCreds(null);
      setSipCredError(err instanceof Error ? err.message : "No SIP endpoint provisioned");
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" })
      .then((r) => (r.ok ? r.json() : { authenticated: false }))
      .then((sess: { authenticated?: boolean }) => {
        if (cancelled) return;
        if (!sess.authenticated) return;
        return api.me().then((sub) => {
          if (!cancelled) return loadAccountData(sub);
        });
      })
      .catch(() => {
        if (!cancelled) {
          void clearSessionCookies();
          setSubscriber(null);
        }
      })
      .finally(() => {
        if (!cancelled) setHydrated(true);
      });
    return () => {
      cancelled = true;
    };
  }, [loadAccountData]);

  const handleRefreshNumbers = useCallback(async () => {
    if (!subscriber) return;
    const nums = await api.getNumbers();
    setNumbers(nums.numbers);
    setActiveCli(nums.active_cli);
  }, [subscriber]);

  const handleSwitchCli = useCallback(
    async (numberId: string) => {
      if (!numberId) return;
      await api.setActiveCli(numberId);
      await handleRefreshNumbers();
    },
    [handleRefreshNumbers]
  );

  const handleSignOut = () => {
    void clearSessionCookies();
    setSipCreds(null);
    setSubscriber(null);
    setNumbers([]);
    setActiveCli("");
  };

  if (!hydrated) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center text-sm text-slate-500">
        Loading Call_Helper…
      </div>
    );
  }

  if (!subscriber) {
    return <LoginScreen onAuthenticated={(sub) => void loadAccountData(sub)} />;
  }

  const regTone =
    phone.registrationStatus === "REGISTERED"
      ? "bg-emerald-50 text-emerald-700 border-emerald-200"
      : phone.registrationStatus === "CONNECTING" || phone.registrationStatus === "RECONNECTING"
      ? "bg-amber-50 text-amber-800 border-amber-200"
      : "bg-rose-50 text-rose-700 border-rose-200";

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col md:flex-row">
      {/* Hidden WebRTC remote audio output */}
      <audio ref={remoteAudioRef} autoPlay playsInline className="hidden" />

      {/* Left-hand Navigation Sidebar */}
      <aside className="w-full md:w-64 shrink-0 bg-white border-b md:border-b-0 md:border-r border-slate-200 flex flex-col">
        <div className="px-5 py-4 border-b border-slate-100 flex items-center gap-3">
          <div className="w-9 h-9 rounded-xl bg-blue-600 text-white flex items-center justify-center shrink-0">
            <PhoneCall className="w-4 h-4" />
          </div>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-slate-900 truncate">Call_Helper</p>
            <p className="text-[11px] text-slate-500 truncate">₹0 WebRTC Lab</p>
          </div>
        </div>

        <nav className="p-3 flex md:flex-col gap-1 overflow-x-auto" aria-label="Primary">
          {NAV_ITEMS.map(({ id, label, icon: Icon }) => {
            const active = activeTab === id;
            return (
              <button
                key={id}
                type="button"
                aria-current={active ? "page" : undefined}
                onClick={() => setActiveTab(id)}
                className={`flex items-center gap-2.5 px-3 py-2.5 rounded-xl text-sm font-medium transition text-left whitespace-nowrap md:whitespace-normal ${
                  active
                    ? "bg-blue-50 text-blue-700"
                    : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                }`}
              >
                <Icon className="w-4 h-4 shrink-0" />
                <span>{label}</span>
              </button>
            );
          })}
        </nav>

        <div className="mt-auto hidden md:block p-4 border-t border-slate-100">
          <p className="text-xs font-medium text-slate-900 truncate">{subscriber.display_name}</p>
          <p className="text-[11px] font-mono text-slate-500 truncate">Acct: {subscriber.account_code}</p>
          <button
            type="button"
            onClick={handleSignOut}
            className="mt-3 w-full py-2 px-3 rounded-lg border border-slate-200 hover:bg-slate-50 text-xs font-medium text-slate-700 flex items-center justify-center gap-1.5"
          >
            <LogOut className="w-3.5 h-3.5" /> Sign Out
          </button>
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="bg-white border-b border-slate-200 px-6 py-3.5 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-base font-semibold text-slate-900">
              {NAV_ITEMS.find((i) => i.id === activeTab)?.label}
            </h1>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {trunkStatus && (
              <span
                data-testid="trunk-status-badge"
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs font-medium ${
                  trunkStatus.trunk_mode === "real_sip"
                    ? "bg-amber-50 text-amber-900 border-amber-300"
                    : "bg-slate-100 text-slate-700 border-slate-200"
                }`}
              >
                {trunkStatus.trunk_mode === "real_sip"
                  ? "Trunk: Live PSTN (Allowlist Protected)"
                  : "Trunk: Mock Carrier (₹0 Lab)"}
              </span>
            )}
            <span className="text-xs text-slate-600 bg-slate-100 px-2.5 py-1 rounded-full font-mono tabular-nums">
              CLI: {activeCli || subscriber.account_code}
            </span>
            <span
              data-testid="reg-status"
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs font-semibold ${regTone}`}
            >
              <span className="w-2 h-2 rounded-full bg-current" />
              {phone.registrationStatus}
            </span>
            <button
              type="button"
              onClick={handleSignOut}
              className="md:hidden p-1.5 rounded-lg border border-slate-200 text-slate-600"
              aria-label="Sign Out"
            >
              <LogOut className="w-4 h-4" />
            </button>
          </div>
        </header>

        {sipCredError && (
          <div className="mx-6 mt-4 text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded-xl px-4 py-2.5">
            {sipCredError}
          </div>
        )}
        {phone.registrationError && (
          <div className="mx-6 mt-4 text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded-xl px-4 py-2.5">
            WebRTC WSS Error: {phone.registrationError}
          </div>
        )}

        <main className="flex-1 p-6 max-w-6xl w-full mx-auto">
          {activeTab === "dialer" && (
            <DialerView
              accountCode={subscriber.account_code}
              numbers={numbers}
              activeCli={activeCli || subscriber.account_code}
              onSwitchCli={handleSwitchCli}
              phone={phone}
            />
          )}
          {activeTab === "numbers" && (
            <MyNumbersView
              numbers={numbers}
              activeCli={activeCli || subscriber.account_code}
              onRefresh={handleRefreshNumbers}
              onSwitchCli={handleSwitchCli}
            />
          )}
          {activeTab === "history" && <HistoryView />}
          {activeTab === "lab" && <NetworkLabView phone={phone} />}
          {activeTab === "compliance" && <ComplianceView subscriber={subscriber} trunkStatus={trunkStatus} />}
        </main>
      </div>
    </div>
  );
}
