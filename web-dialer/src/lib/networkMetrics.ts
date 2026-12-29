export function formatInrSavings(amount: number): string {
  const safe = Number.isFinite(amount) ? Math.max(0, amount) : 0;
  return `₹${safe.toFixed(2)}`;
}

export function formatOffloadPct(pct: number): string {
  const safe = Number.isFinite(pct) ? Math.min(100, Math.max(0, pct)) : 0;
  return `${safe.toFixed(1)}%`;
}

export function continuityBadgeLabel(
  enabled: boolean,
  connected: boolean,
): { label: string; healthy: boolean } {
  if (!enabled) {
    return { label: "Disabled", healthy: false };
  }
  return connected
    ? { label: "Connected", healthy: true }
    : { label: "Reconnecting", healthy: false };
}
