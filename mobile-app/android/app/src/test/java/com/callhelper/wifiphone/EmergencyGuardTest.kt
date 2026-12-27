package com.callhelper.wifiphone.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class EmergencyGuardTest {

    @Test
    fun recognizesAllEmergencyNumbersWithFormattingVariants() {
        val base = listOf("112", "911", "100", "101", "102", "108", "999")
        for (code in base) {
            assertTrue("Expected $code to be emergency", EmergencyGuard.isEmergency(code))
            assertTrue("Expected +91$code to be emergency", EmergencyGuard.isEmergency("+91$code"))
            assertTrue("Expected spaced $code to be emergency", EmergencyGuard.isEmergency("  +91 $code  "))
            assertTrue("Expected dashed $code to be emergency", EmergencyGuard.isEmergency("+$code"))
        }
        assertEquals("112", EmergencyGuard.normalize("  +91-112 "))
        assertEquals("108", EmergencyGuard.normalize("(108)"))
    }

    @Test
    fun allowsNormalExtensionsAndNumbers() {
        val normal = listOf(
            "",
            "1001",
            "1002",
            "1120",
            "9110",
            "+918000001001",
            "+919999000001",
            "+919800000001",
            "1001@callhelper.local",
        )
        for (num in normal) {
            assertFalse("Expected '$num' NOT to be emergency", EmergencyGuard.isEmergency(num))
        }
    }
}
