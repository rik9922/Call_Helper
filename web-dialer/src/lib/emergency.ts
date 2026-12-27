export const EMERGENCY_NUMBERS = new Set(["112", "911", "100", "101", "102", "108", "999"]);

export function normalizeEmergencyTarget(raw: string): string {
  const compact = raw.trim().replace(/[\s\-().]/g, "");
  if (compact.startsWith("+91") && compact.length >= 6) {
    return compact.slice(3);
  }
  if (compact.startsWith("+")) {
    return compact.slice(1);
  }
  return compact;
}

export function isEmergencyNumber(raw: string): boolean {
  return EMERGENCY_NUMBERS.has(normalizeEmergencyTarget(raw));
}
