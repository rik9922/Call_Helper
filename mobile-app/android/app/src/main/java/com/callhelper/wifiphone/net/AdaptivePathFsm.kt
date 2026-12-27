package com.callhelper.wifiphone.net

/**
 * Gate 7 (DOC-06): Deterministic client-side Adaptive Path-Selection FSM & EWMA monitor.
 * Mirrors control-api/app/path_fsm.py thresholds:
 *   - EWMA alpha = 0.35
 *   - 3 consecutive 1s bad samples (loss>5% OR RTT>350ms) -> DEGRADED
 *   - 5 consecutive clean samples (loss<=3% AND RTT<=250ms) -> HEALTHY recovery
 *   - 2500 ms RTP silence or onNetworkLost() -> immediate hard drop (ICE_RESTART)
 */
data class PathTransitionEvent(
    val fromPath: String,
    val toPath: String,
    val fsmState: String,
    val triggerMetric: String,
    val transitionMs: Int,
    val ewmaRttMs: Double,
    val ewmaLossPct: Double,
)

class AdaptivePathFsm(initialPath: String = "direct_ip") {
    var activePath: String = initialPath
        private set
    var state: String = "HEALTHY"
        private set
    var ewmaRttMs: Double? = null
        private set
    var ewmaLossPct: Double? = null
        private set

    private var badStreak = 0
    private var cleanStreak = 0

    @Synchronized
    fun reset(initialPath: String = "direct_ip") {
        activePath = initialPath
        state = "HEALTHY"
        ewmaRttMs = null
        ewmaLossPct = null
        badStreak = 0
        cleanStreak = 0
    }

    @Synchronized
    fun onHardDrop(reason: String, targetPath: String = activePath, transitionMs: Int = 0): PathTransitionEvent {
        badStreak = 0
        cleanStreak = 0
        val prev = activePath
        activePath = targetPath
        state = if (targetPath == "turn_relay") "TURN_TLS_FALLBACK" else "ICE_RESTART"
        return PathTransitionEvent(
            fromPath = prev,
            toPath = activePath,
            fsmState = state,
            triggerMetric = reason,
            transitionMs = transitionMs.coerceAtLeast(0),
            ewmaRttMs = ewmaRttMs ?: 0.0,
            ewmaLossPct = ewmaLossPct ?: 0.0,
        )
    }

    @Synchronized
    fun onRecovered(reason: String, transitionMs: Int = 0): PathTransitionEvent {
        badStreak = 0
        cleanStreak = 0
        val prev = activePath
        state = "HEALTHY"
        return PathTransitionEvent(
            fromPath = prev,
            toPath = activePath,
            fsmState = state,
            triggerMetric = reason,
            transitionMs = transitionMs.coerceAtLeast(0),
            ewmaRttMs = ewmaRttMs ?: 0.0,
            ewmaLossPct = ewmaLossPct ?: 0.0,
        )
    }

    @Synchronized
    fun onSample(
        rttMs: Double,
        lossPct: Double,
        rtpSilenceMs: Long,
        hasFreshRx: Boolean = true,
    ): PathTransitionEvent? {
        val alpha = 0.35
        ewmaRttMs = ewmaRttMs?.let { alpha * rttMs + (1.0 - alpha) * it } ?: rttMs
        ewmaLossPct = ewmaLossPct?.let { alpha * lossPct + (1.0 - alpha) * it } ?: lossPct
        val curRtt = ewmaRttMs ?: 0.0
        val curLoss = ewmaLossPct ?: 0.0

        if (rtpSilenceMs >= 2500L) {
            badStreak = 0
            cleanStreak = 0
            return if (state == "HEALTHY") {
                onHardDrop("rtp_silence_ms=$rtpSilenceMs>=2500")
            } else {
                null
            }
        }

        val isBad = curLoss > 5.0 || curRtt > 350.0
        val isClean = hasFreshRx && rtpSilenceMs < 1500L && curLoss <= 3.0 && curRtt <= 250.0

        if (isBad) {
            badStreak += 1
            cleanStreak = 0
            if (badStreak >= 3 && state != "DEGRADED") {
                badStreak = 0
                val prev = activePath
                state = "DEGRADED"
                return PathTransitionEvent(
                    fromPath = prev,
                    toPath = activePath,
                    fsmState = state,
                    triggerMetric = "ewma_loss=${"%.1f".format(curLoss)}%,ewma_rtt=${"%.0f".format(curRtt)}ms (3/3s)",
                    transitionMs = 0,
                    ewmaRttMs = curRtt,
                    ewmaLossPct = curLoss,
                )
            }
            return null
        }

        badStreak = 0
        if (isClean) {
            cleanStreak += 1
            if (state in listOf("DEGRADED", "ICE_RESTART", "TURN_TLS_FALLBACK") && cleanStreak >= 5) {
                cleanStreak = 0
                val prev = activePath
                state = "HEALTHY"
                return PathTransitionEvent(
                    fromPath = prev,
                    toPath = activePath,
                    fsmState = state,
                    triggerMetric = "recovered_clean (5s)",
                    transitionMs = 0,
                    ewmaRttMs = curRtt,
                    ewmaLossPct = curLoss,
                )
            }
        } else {
            cleanStreak = 0
        }
        return null
    }
}
