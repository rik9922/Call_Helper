package com.callhelper.wifiphone.lan

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class LanCryptoCanonicalTest {

    @Test
    fun extractsAndNormalizesDtlsFingerprint() {
        val sdp = """
            v=0
            o=- 123 2 IN IP4 127.0.0.1
            a=fingerprint:sha-256 aa:bb:cc:dd:00:11:22:33
            m=audio 9 UDP/TLS/RTP/SAVPF 111
        """.trimIndent()
        assertEquals("AA:BB:CC:DD:00:11:22:33", LanCrypto.extractDtlsFingerprint(sdp))

        val sdpUpper = "a=fingerprint:sha-256 FF:EE:DD:CC:11:22:33:44\r\n"
        assertEquals("FF:EE:DD:CC:11:22:33:44", LanCrypto.extractDtlsFingerprint(sdpUpper))

        assertNull(LanCrypto.extractDtlsFingerprint("v=0\nm=audio 9 RTP/AVP 0\n"))
    }

    @Test
    fun canonicalPayloadBytesMatchPythonSortedCompactJson() {
        val bytes = LanCrypto.canonicalPayloadBytes(
            callId = "call/123",
            peerId = "0123456789abcdef",
            pubkeyB64 = "AbC/dEf+123=",
            dtlsFp = "aa:bb:cc:dd",
            nonce = "n0nc3",
            ts = 1798300000L,
        )
        val expected = """{"call_id":"call/123","dtls_fingerprint":"AA:BB:CC:DD","nonce":"n0nc3","peer_id":"0123456789abcdef","pubkey_b64":"AbC/dEf+123=","ts":1798300000}"""
        assertEquals(expected, bytes.toString(Charsets.UTF_8))
    }

    @Test
    fun canonicalBeaconBytesMatchPythonSortedCompactJson() {
        val bytes = LanCrypto.canonicalBeaconBytes(
            peerId = "abcdef0123456789",
            name = "poco/f4",
            ip = "192.168.1.37",
            port = 8768,
            scheme = "http",
            pubkeyB64 = "XyZ/123+=",
            ts = 1798300001L,
        )
        val expected = """{"ip":"192.168.1.37","name":"poco/f4","peer_id":"abcdef0123456789","port":8768,"pubkey_b64":"XyZ/123+=","scheme":"http","ts":1798300001}"""
        assertEquals(expected, bytes.toString(Charsets.UTF_8))
    }
}
