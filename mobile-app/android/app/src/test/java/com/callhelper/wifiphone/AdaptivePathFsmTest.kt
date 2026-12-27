package com.callhelper.wifiphone.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AdaptivePathFsmTest {

    @Test
    fun ewmaSmoothingMatchesAlpha035() {
        val fsm = AdaptivePathFsm("direct_ip")
        assertNull(fsm.onSample(rttMs = 100.0, lossPct = 0.0, rtpSilenceMs = 0L))
        assertEquals(100.0, fsm.ewmaRttMs!!, 1e-6)
        assertEquals(0.0, fsm.ewmaLossPct!!, 1e-6)

        assertNull(fsm.onSample(rttMs = 200.0, lossPct = 10.0, rtpSilenceMs = 0L))
        assertEquals(0.35 * 200.0 + 0.65 * 100.0, fsm.ewmaRttMs!!, 1e-6)
        assertEquals(0.35 * 10.0 + 0.65 * 0.0, fsm.ewmaLossPct!!, 1e-6)
    }

    @Test
    fun degradesAfterThreeConsecutiveBadSamplesAndRecoversAfterFiveClean() {
        val fsm = AdaptivePathFsm("direct_ip")

        // Two bad samples must stay HEALTHY
        assertNull(fsm.onSample(rttMs = 500.0, lossPct = 0.0, rtpSilenceMs = 100L))
        assertEquals("HEALTHY", fsm.state)
        assertNull(fsm.onSample(rttMs = 500.0, lossPct = 0.0, rtpSilenceMs = 100L))
        assertEquals("HEALTHY", fsm.state)

        // Third bad sample transitions to DEGRADED
        val degraded = fsm.onSample(rttMs = 500.0, lossPct = 0.0, rtpSilenceMs = 100L)
        assertNotNull(degraded)
        assertEquals("DEGRADED", degraded!!.fsmState)
        assertEquals("direct_ip", degraded.fromPath)
        assertEquals("direct_ip", degraded.toPath)
        assertEquals("DEGRADED", fsm.state)

        // Warm EWMA back into clean range (loss<=3%, rtt<=250ms) and verify 5 clean samples recover
        val samples = mutableListOf<PathTransitionEvent?>()
        var cleanCount = 0
        repeat(20) {
            if (fsm.state == "HEALTHY") return@repeat
            val ev = fsm.onSample(rttMs = 40.0, lossPct = 0.0, rtpSilenceMs = 50L, hasFreshRx = true)
            if ((fsm.ewmaRttMs ?: 999.0) <= 250.0 && (fsm.ewmaLossPct ?: 99.0) <= 3.0) {
                cleanCount += 1
            } else {
                cleanCount = 0
            }
            samples.add(ev)
        }
        assertEquals("HEALTHY", fsm.state)
        assertEquals(5, cleanCount)
        val recovered = samples.filterNotNull().single()
        assertEquals("HEALTHY", recovered.fsmState)
        assertTrue(recovered.triggerMetric.contains("recovered_clean"))
    }

    @Test
    fun staleRxPreventsPrematureRecovery() {
        val fsm = AdaptivePathFsm("direct_ip")
        repeat(3) { fsm.onSample(rttMs = 50.0, lossPct = 10.0, rtpSilenceMs = 0L) }
        assertEquals("DEGRADED", fsm.state)

        repeat(10) {
            val ev = fsm.onSample(rttMs = 20.0, lossPct = 0.0, rtpSilenceMs = 100L, hasFreshRx = false)
            assertNull(ev)
        }
        assertEquals("DEGRADED", fsm.state)
    }

    @Test
    fun rtpSilenceTriggersImmediateIceRestart() {
        val fsm = AdaptivePathFsm("direct_ip")
        val ev = fsm.onSample(rttMs = 20.0, lossPct = 0.0, rtpSilenceMs = 2500L)
        assertNotNull(ev)
        assertEquals("ICE_RESTART", ev!!.fsmState)
        assertTrue(ev.triggerMetric.contains("rtp_silence_ms=2500>=2500"))
        assertEquals("ICE_RESTART", fsm.state)

        // Subsequent silence while already non-HEALTHY does not re-emit
        assertNull(fsm.onSample(rttMs = 20.0, lossPct = 0.0, rtpSilenceMs = 3000L))
    }

    @Test
    fun hardDropToTurnRelayAndManualRecoveryAndReset() {
        val fsm = AdaptivePathFsm("direct_ip")
        val drop = fsm.onHardDrop("network_lost", targetPath = "turn_relay", transitionMs = 123)
        assertEquals("TURN_TLS_FALLBACK", drop.fsmState)
        assertEquals("direct_ip", drop.fromPath)
        assertEquals("turn_relay", drop.toPath)
        assertEquals(123, drop.transitionMs)
        assertEquals("turn_relay", fsm.activePath)

        val rec = fsm.onRecovered("ice_restart_complete", transitionMs = 450)
        assertEquals("HEALTHY", rec.fsmState)
        assertEquals(450, rec.transitionMs)
        assertEquals("HEALTHY", fsm.state)

        fsm.reset("direct_ip")
        assertEquals("direct_ip", fsm.activePath)
        assertEquals("HEALTHY", fsm.state)
        assertNull(fsm.ewmaRttMs)
        assertNull(fsm.ewmaLossPct)
    }
}
