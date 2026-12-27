package com.callhelper.wifiphone.net

/**
 * Shared emergency-number guard so VoIP call paths always block emergency numbers
 * and hand them off to the phone's native cellular dialer (Gate 9 compliance).
 */
object EmergencyGuard {
    val EMERGENCY_NUMBERS: Set<String> = setOf("112", "911", "100", "101", "102", "108", "999")

    private val STRIP_REGEX = Regex("[\\s\\-().]")

    fun normalize(raw: String): String {
        val compact = raw.trim().replace(STRIP_REGEX, "")
        return when {
            compact.startsWith("+91") && compact.length >= 6 -> compact.removePrefix("+91")
            compact.startsWith("+") -> compact.removePrefix("+")
            else -> compact
        }
    }

    fun isEmergency(raw: String): Boolean = normalize(raw) in EMERGENCY_NUMBERS
}
