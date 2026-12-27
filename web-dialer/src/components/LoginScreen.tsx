"use client";

import { useState } from "react";
import { KeyRound, PhoneCall, ShieldCheck } from "lucide-react";
import { api, setSessionCookies } from "@/lib/api";
import { loadEd25519PrivateKey, saveEd25519PrivateKey } from "@/lib/ed25519Store";
import type { Subscriber } from "@/lib/types";

interface LoginScreenProps {
  onAuthenticated: (subscriber: Subscriber) => void;
}

function bytesToBase64(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let bin = "";
  for (let i = 0; i < arr.length; i += 1) {
    bin += String.fromCharCode(arr[i]);
  }
  return window.btoa(bin);
}

function base64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  const bin = window.atob(b64.trim());
  const buf = new ArrayBuffer(bin.length);
  const out = new Uint8Array(buf);
  for (let i = 0; i < bin.length; i += 1) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

export function LoginScreen({ onAuthenticated }: LoginScreenProps) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [authMethod, setAuthMethod] = useState<"password" | "ed25519">("password");
  const [identifier, setIdentifier] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [inviteCode, setInviteCode] = useState("");
  const [privateKeyInput, setPrivateKeyInput] = useState("");
  const [statusNote, setStatusNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const ensureWebCryptoEd25519 = () => {
    if (typeof window === "undefined" || !window.crypto?.subtle) {
      throw new Error("Web Crypto API is unavailable. Open over HTTPS (localhost or local Wi-Fi cert).");
    }
  };

  const handlePasswordSubmit = async () => {
    if (mode === "login") {
      const res = await api.login(identifier.trim(), password);
      await setSessionCookies(res.access_token, res.refresh_token);
      onAuthenticated(res.subscriber);
    } else {
      const res = await api.register({
        account_code: identifier.trim(),
        display_name: displayName.trim() || identifier.trim(),
        email: email.trim() || undefined,
        password,
        invite_code: inviteCode.trim() || undefined,
      });
      await setSessionCookies(res.access_token, res.refresh_token);
      onAuthenticated(res.subscriber);
    }
  };

  const handleEd25519Submit = async () => {
    ensureWebCryptoEd25519();
    const acct = identifier.trim();
    if (!acct) throw new Error("Enter an account ID.");

    if (mode === "register") {
      setStatusNote("Generating non-extractable Ed25519 keypair in IndexedDB…");
      const keyPair = (await window.crypto.subtle.generateKey(
        { name: "Ed25519" },
        false,
        ["sign", "verify"]
      )) as CryptoKeyPair;

      const rawPub = await window.crypto.subtle.exportKey("raw", keyPair.publicKey);
      const pubB64 = bytesToBase64(rawPub);

      const res = await api.register({
        account_code: acct,
        display_name: displayName.trim() || acct,
        email: email.trim() || undefined,
        ed25519_public_key: pubB64,
        invite_code: inviteCode.trim() || undefined,
      });
      await saveEd25519PrivateKey(acct, keyPair.privateKey);
      await setSessionCookies(res.access_token, res.refresh_token);
      onAuthenticated(res.subscriber);
    } else {
      let privKey: CryptoKey | null = null;
      if (privateKeyInput.trim()) {
        privKey = await window.crypto.subtle.importKey(
          "pkcs8",
          base64ToBytes(privateKeyInput.trim()),
          { name: "Ed25519" },
          false,
          ["sign"]
        );
      } else {
        privKey = await loadEd25519PrivateKey(acct);
      }
      if (!privKey) {
        throw new Error(`No Ed25519 private key found for '${acct}'. Paste your PKCS8 key or create an Ed25519 account first.`);
      }
      setStatusNote("Requesting one-time challenge nonce…");
      const { nonce } = await api.ed25519Challenge(acct);

      const sigBuf = await window.crypto.subtle.sign(
        { name: "Ed25519" },
        privKey,
        new TextEncoder().encode(nonce)
      );
      setStatusNote("Verifying signature…");
      const res = await api.ed25519Verify(acct, nonce, bytesToBase64(sigBuf));
      await setSessionCookies(res.access_token, res.refresh_token);
      onAuthenticated(res.subscriber);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setStatusNote(null);
    setLoading(true);
    try {
      if (authMethod === "ed25519") {
        await handleEd25519Submit();
      } else {
        await handlePasswordSubmit();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed");
      setStatusNote(null);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center p-6">
      <div className="w-full max-w-md bg-white border border-slate-200 rounded-2xl shadow-sm p-8">
        <div className="flex items-center gap-3 mb-6">
          <div className="w-10 h-10 rounded-xl bg-blue-600 text-white flex items-center justify-center">
            <PhoneCall className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-900 tracking-tight">Call_Helper</h1>
            <p className="text-xs text-slate-500">SIM-less Wi-Fi-first WebRTC Dialer · ₹0 Local Lab</p>
          </div>
        </div>

        <div className="flex items-center gap-2 text-xs text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-3 py-2 mb-5">
          <ShieldCheck className="w-4 h-4 shrink-0" />
          <span>Zero SMS OTP required — authenticate with password or browser Ed25519 keypair.</span>
        </div>

        <div className="grid grid-cols-2 gap-1 p-1 bg-slate-100 rounded-lg mb-3" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "login"}
            onClick={() => {
              setMode("login");
              setError(null);
            }}
            className={`py-2 text-sm font-medium rounded-md transition ${
              mode === "login" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
            }`}
          >
            Sign In
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "register"}
            onClick={() => {
              setMode("register");
              setError(null);
            }}
            className={`py-2 text-sm font-medium rounded-md transition ${
              mode === "register" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
            }`}
          >
            Create Account
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2 mb-5">
          <button
            type="button"
            data-testid="auth-method-password"
            onClick={() => {
              setAuthMethod("password");
              setError(null);
            }}
            className={`py-1.5 text-xs font-medium rounded-lg border transition ${
              authMethod === "password"
                ? "bg-blue-50 text-blue-700 border-blue-200"
                : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50"
            }`}
          >
            Password
          </button>
          <button
            type="button"
            data-testid="auth-method-ed25519"
            onClick={() => {
              setAuthMethod("ed25519");
              setError(null);
            }}
            className={`py-1.5 text-xs font-medium rounded-lg border transition ${
              authMethod === "ed25519"
                ? "bg-blue-50 text-blue-700 border-blue-200"
                : "bg-white text-slate-600 border-slate-200 hover:bg-slate-50"
            }`}
          >
            Ed25519 Keypair
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="auth-identifier" className="block text-sm font-medium text-slate-700 mb-1">
              {mode === "login" ? "Account ID or Email" : "Account Code"}
            </label>
            <input
              id="auth-identifier"
              name="identifier"
              type="text"
              required
              autoComplete="username"
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              placeholder={mode === "login" ? "1001 or 1001@callhelper.local" : "e.g. 1004"}
              className="w-full px-3.5 py-2.5 text-sm bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
            />
          </div>

          {mode === "register" && (
            <>
              <div>
                <label htmlFor="auth-display-name" className="block text-sm font-medium text-slate-700 mb-1">
                  Display Name
                </label>
                <input
                  id="auth-display-name"
                  type="text"
                  required
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="Alice Wi-Fi"
                  className="w-full px-3.5 py-2.5 text-sm bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
                />
              </div>
              <div>
                <label htmlFor="auth-email" className="block text-sm font-medium text-slate-700 mb-1">
                  Email (optional)
                </label>
                <input
                  id="auth-email"
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="alice@callhelper.local"
                  className="w-full px-3.5 py-2.5 text-sm bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
                />
              </div>
              <div>
                <label htmlFor="auth-invite-code" className="block text-sm font-medium text-slate-700 mb-1">
                  Invite Code
                </label>
                <input
                  id="auth-invite-code"
                  type="password"
                  autoComplete="off"
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder="Required in invite-only mode"
                  className="w-full px-3.5 py-2.5 text-sm font-mono bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
                />
              </div>
            </>
          )}

          {authMethod === "password" ? (
            <div>
              <label htmlFor="auth-password" className="block text-sm font-medium text-slate-700 mb-1">
                Password
              </label>
              <input
                id="auth-password"
                name="password"
                type="password"
                required
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter password"
                className="w-full px-3.5 py-2.5 text-sm bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
              />
            </div>
          ) : mode === "login" ? (
            <div>
              <label htmlFor="auth-ed25519-priv" className="block text-sm font-medium text-slate-700 mb-1">
                Ed25519 Private Key (optional if saved in browser)
              </label>
              <input
                id="auth-ed25519-priv"
                type="password"
                value={privateKeyInput}
                onChange={(e) => setPrivateKeyInput(e.target.value)}
                placeholder="Leave blank to use stored browser key"
                className="w-full px-3.5 py-2.5 text-sm font-mono bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-600"
              />
            </div>
          ) : (
            <p className="text-xs text-slate-600 bg-slate-50 border border-slate-200 rounded-lg px-3 py-2">
              A fresh <strong>Ed25519 keypair</strong> will be generated locally via Web Crypto. Only the public key is
              sent to <code className="font-mono">control-api</code>.
            </p>
          )}

          {statusNote && <p className="text-xs text-blue-700">{statusNote}</p>}

          {error && (
            <div role="alert" className="text-sm text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-3 py-2">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 px-4 bg-blue-600 hover:bg-blue-700 disabled:bg-blue-400 text-white text-sm font-medium rounded-lg transition flex items-center justify-center gap-2"
          >
            <KeyRound className="w-4 h-4" />
            {loading
              ? "Authenticating…"
              : authMethod === "ed25519"
              ? mode === "login"
                ? "Sign Challenge & Connect"
                : "Generate Key & Create Account"
              : mode === "login"
              ? "Sign In & Connect WebRTC"
              : "Create SIM-less Account"}
          </button>
        </form>

        <p className="mt-6 text-xs text-slate-500 leading-relaxed border-t border-slate-100 pt-4">
          Pre-seeded WebRTC lab accounts: <code className="font-mono text-slate-700">1001</code>,{" "}
          <code className="font-mono text-slate-700">1002</code>, and{" "}
          <code className="font-mono text-slate-700">1003</code> (passwords in gitignored{" "}
          <code className="font-mono text-slate-700">infra/.env</code>). Any new account (<code className="font-mono">1004+</code>)
          provisions dynamically in Asterisk PJSIP Realtime.
        </p>
      </div>
    </div>
  );
}
