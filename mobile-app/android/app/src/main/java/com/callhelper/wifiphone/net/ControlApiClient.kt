package com.callhelper.wifiphone.net

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * Talks directly to Call_Helper control-api via the Mac's mkcert HTTPS endpoint
 * (https://<serverHost>:3000/api/v1/...). Zero adb reverse required.
 * Platform TrustManager automatically trusts res/raw/callhelper_root_ca.pem.
 */
class ControlApiClient(private var serverHost: String) {

    private val jsonType = "application/json; charset=utf-8".toMediaType()
    private val http = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .writeTimeout(10, TimeUnit.SECONDS)
        .build()

    @Volatile
    var jwtToken: String? = null

    @Volatile
    var refreshToken: String? = null

    @Volatile
    var onTokensRotated: ((String, String?) -> Unit)? = null

    fun setHost(host: String) {
        serverHost = host.trim()
    }

    private fun baseUrl(): String = "https://$serverHost:3000"

    private fun reqBuilder(path: String): Request.Builder {
        val b = Request.Builder().url("${baseUrl()}$path")
        jwtToken?.let { b.header("Authorization", "Bearer $it") }
        return b
    }

    fun refreshSessionIfPossible(): Boolean {
        val rt = refreshToken?.takeIf { it.isNotBlank() } ?: return false
        val body = JSONObject().put("refresh_token", rt).toString().toRequestBody(jsonType)
        return runCatching {
            http.newCall(Request.Builder().url("${baseUrl()}/api/v1/auth/refresh").post(body).build()).execute().use { resp ->
                if (!resp.isSuccessful) return false
                val obj = JSONObject(resp.body?.string().orEmpty())
                val newJwt = obj.getString("access_token")
                val newRt = obj.optString("refresh_token").takeIf { it.isNotBlank() }
                jwtToken = newJwt
                refreshToken = newRt ?: refreshToken
                onTokensRotated?.invoke(newJwt, refreshToken)
                true
            }
        }.getOrDefault(false)
    }

    private fun executeWithRefresh(requestFn: () -> Request): okhttp3.Response {
        val resp = http.newCall(requestFn()).execute()
        if (resp.code == 401 && refreshSessionIfPossible()) {
            resp.close()
            return http.newCall(requestFn()).execute()
        }
        return resp
    }

    fun login(identifier: String, password: String): SubscriberInfo {
        val body = JSONObject()
            .put("identifier", identifier.trim())
            .put("password", password)
            .toString()
            .toRequestBody(jsonType)
        http.newCall(Request.Builder().url("${baseUrl()}/api/v1/auth/login").post(body).build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Login failed (${resp.code}): $raw")
            val obj = JSONObject(raw)
            jwtToken = obj.getString("access_token")
            refreshToken = obj.optString("refresh_token").takeIf { it.isNotBlank() }
            val s = obj.getJSONObject("subscriber")
            return SubscriberInfo(
                id = s.getString("id"),
                accountCode = s.getString("account_code"),
                displayName = s.optString("display_name", s.getString("account_code")),
                sipUsername = s.getString("sip_username"),
            )
        }
    }

    fun registerEd25519(
        accountCode: String,
        displayName: String,
        publicKeyB64: String,
        inviteCode: String? = null,
    ): SubscriberInfo {
        val body = JSONObject()
            .put("account_code", accountCode.trim())
            .put("display_name", displayName.trim().ifBlank { accountCode.trim() })
            .put("ed25519_public_key", publicKeyB64)
            .apply {
                if (!inviteCode.isNullOrBlank()) put("invite_code", inviteCode.trim())
            }
            .toString()
            .toRequestBody(jsonType)
        http.newCall(Request.Builder().url("${baseUrl()}/api/v1/auth/register").post(body).build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Ed25519 register failed (${resp.code}): $raw")
            val obj = JSONObject(raw)
            jwtToken = obj.getString("access_token")
            refreshToken = obj.optString("refresh_token").takeIf { it.isNotBlank() }
            val s = obj.getJSONObject("subscriber")
            return SubscriberInfo(
                id = s.getString("id"),
                accountCode = s.getString("account_code"),
                displayName = s.optString("display_name", s.getString("account_code")),
                sipUsername = s.getString("sip_username"),
            )
        }
    }

    fun ed25519Challenge(identifier: String): String {
        val body = JSONObject()
            .put("identifier", identifier.trim())
            .toString()
            .toRequestBody(jsonType)
        http.newCall(Request.Builder().url("${baseUrl()}/api/v1/auth/ed25519/challenge").post(body).build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Challenge failed (${resp.code}): $raw")
            return JSONObject(raw).getString("nonce")
        }
    }

    fun ed25519Verify(identifier: String, nonce: String, signatureB64: String): SubscriberInfo {
        val body = JSONObject()
            .put("identifier", identifier.trim())
            .put("nonce", nonce)
            .put("signature", signatureB64)
            .toString()
            .toRequestBody(jsonType)
        http.newCall(Request.Builder().url("${baseUrl()}/api/v1/auth/ed25519/verify").post(body).build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Ed25519 verify failed (${resp.code}): $raw")
            val obj = JSONObject(raw)
            jwtToken = obj.getString("access_token")
            refreshToken = obj.optString("refresh_token").takeIf { it.isNotBlank() }
            val s = obj.getJSONObject("subscriber")
            return SubscriberInfo(
                id = s.getString("id"),
                accountCode = s.getString("account_code"),
                displayName = s.optString("display_name", s.getString("account_code")),
                sipUsername = s.getString("sip_username"),
            )
        }
    }

    fun getNumbers(): Pair<String, List<VirtualNumberItem>> {
        executeWithRefresh { reqBuilder("/api/v1/numbers").get().build() }.use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Numbers failed (${resp.code}): $raw")
            val obj = JSONObject(raw)
            val activeCli = obj.optString("active_cli", "")
            val arr = obj.optJSONArray("numbers") ?: JSONArray()
            val list = buildList {
                for (i in 0 until arr.length()) {
                    val item = arr.getJSONObject(i)
                    add(
                        VirtualNumberItem(
                            id = item.getString("id"),
                            numberE164 = item.getString("number_e164"),
                            numberType = item.optString("number_type", "virtual_did"),
                            label = item.optString("label", "Line"),
                            isDefaultCli = item.optBoolean("is_default_cli", false),
                        )
                    )
                }
            }
            return activeCli to list
        }
    }

    fun setActiveCli(numberId: String) {
        val empty = "{}".toRequestBody(jsonType)
        http.newCall(reqBuilder("/api/v1/numbers/$numberId/active-cli").post(empty).build()).execute().use { resp ->
            if (!resp.isSuccessful) throw IllegalStateException("Switch CLI failed (${resp.code})")
        }
    }

    fun resolveRoute(target: String, _caller: String): RoutePreview {
        val tEnc = URLEncoder.encode(target.trim(), "UTF-8")
        http.newCall(reqBuilder("/api/v1/route/preview?target=$tEnc").get().build()).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                return RoutePreview("ROUTE_BLOCKED_PSTN", 0.0)
            }
            val obj = JSONObject(raw)
            val online = if (obj.isNull("ip_online")) null else obj.optBoolean("ip_online")
            return RoutePreview(
                routeDecision = obj.optString("route_decision", "ROUTE_FREE_IP"),
                costPerMinInr = obj.optDouble("cost_per_min_inr", 0.0),
                fallbackNumber = obj.optString("fallback_number", ""),
                ipOnline = online,
            )
        }
    }

    fun getSipCredentials(): SipCredentials {
        val hEnc = URLEncoder.encode(serverHost, "UTF-8")
        executeWithRefresh { reqBuilder("/api/v1/auth/sip-credentials?host=$hEnc").get().build() }.use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("SIP creds failed (${resp.code}): $raw")
            val obj = JSONObject(raw)
            val iceArr = obj.optJSONArray("ice_servers") ?: JSONArray()
            val iceList = buildList {
                for (i in 0 until iceArr.length()) {
                    val item = iceArr.getJSONObject(i)
                    val urls = item.optString("urls")
                    if (urls.isNotBlank()) {
                        add(
                            SipIceServer(
                                urls = urls,
                                username = item.optString("username").takeIf { it.isNotBlank() },
                                credential = item.optString("credential").takeIf { it.isNotBlank() },
                            )
                        )
                    }
                }
            }
            return SipCredentials(
                sipUsername = obj.getString("sip_username"),
                sipPassword = obj.getString("sip_password"),
                sipDomain = obj.getString("sip_domain"),
                sipUri = obj.getString("sip_uri"),
                wssUrl = obj.getString("wss_url"),
                iceServers = iceList,
                signalWssUrl = obj.optString("signal_wss_url", ""),
            )
        }
    }

    fun registerPushToken(deviceId: String, fcmToken: String, appVersion: String) {
        val body = JSONObject()
            .put("device_id", deviceId.trim())
            .put("fcm_token", fcmToken.trim())
            .put("platform", "android")
            .put("app_version", appVersion)
            .toString()
            .toRequestBody(jsonType)
        http.newCall(reqBuilder("/api/v1/devices/push-token").post(body).build()).execute().use { resp ->
            if (!resp.isSuccessful) {
                throw IllegalStateException("Push token register failed (${resp.code})")
            }
        }
    }

    fun deletePushToken(deviceId: String) {
        val dEnc = URLEncoder.encode(deviceId.trim(), "UTF-8")
        http.newCall(reqBuilder("/api/v1/devices/push-token/$dEnc").delete().build()).execute().use { _ ->
            // Best-effort cleanup on logout
        }
    }

    fun recordPathTransition(
        callSessionId: String,
        fromPath: String,
        toPath: String,
        fsmState: String,
        triggerMetric: String,
        transitionMs: Int,
        ewmaRttMs: Double,
        ewmaLossPct: Double,
    ): Boolean {
        if (jwtToken.isNullOrBlank() || serverHost.isBlank()) return false
        val snapshot = JSONObject()
            .put("ewma_rtt_ms", ewmaRttMs)
            .put("ewma_loss_pct", ewmaLossPct)
        val body = JSONObject()
            .put("call_session_id", callSessionId)
            .put("from_path", fromPath)
            .put("to_path", toPath)
            .put("fsm_state", fsmState)
            .put("trigger_metric", triggerMetric)
            .put("transition_ms", transitionMs.coerceAtLeast(0))
            .put("score_snapshot", snapshot)
            .toString()
            .toRequestBody(jsonType)
        return runCatching {
            executeWithRefresh { reqBuilder("/api/v1/path/transitions").post(body).build() }.use { resp ->
                if (!resp.isSuccessful) {
                    android.util.Log.w("ControlApiClient", "recordPathTransition HTTP ${resp.code}")
                }
                resp.isSuccessful
            }
        }.onFailure { err ->
            android.util.Log.w("ControlApiClient", "recordPathTransition failed: ${err.message}")
        }.getOrDefault(false)
    }

    fun getConsents(): List<ConsentRecordItem> {
        executeWithRefresh { reqBuilder("/api/v1/auth/consent").get().build() }.use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Consents fetch failed (${resp.code})")
            val arr = JSONArray(raw)
            return buildList {
                for (i in 0 until arr.length()) {
                    val item = arr.getJSONObject(i)
                    add(
                        ConsentRecordItem(
                            id = item.getString("id"),
                            policyVersion = item.optString("policy_version", "2026.1"),
                            consentType = item.getString("consent_type"),
                            granted = item.optBoolean("granted", false),
                            recordedAt = item.optString("recorded_at", ""),
                        )
                    )
                }
            }
        }
    }

    fun recordConsent(policyVersion: String, consentType: String, granted: Boolean): ConsentRecordItem {
        val body = JSONObject()
            .put("policy_version", policyVersion)
            .put("consent_type", consentType)
            .put("granted", granted)
            .toString()
            .toRequestBody(jsonType)
        executeWithRefresh { reqBuilder("/api/v1/auth/consent").post(body).build() }.use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("Record consent failed (${resp.code})")
            val item = JSONObject(raw)
            return ConsentRecordItem(
                id = item.getString("id"),
                policyVersion = item.optString("policy_version", policyVersion),
                consentType = item.optString("consent_type", consentType),
                granted = item.optBoolean("granted", granted),
                recordedAt = item.optString("recorded_at", ""),
            )
        }
    }

    fun exportMyDataSummary(): DpdpExportSummary {
        executeWithRefresh { reqBuilder("/api/v1/auth/export").get().build() }.use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("DPDP export failed (${resp.code})")
            val obj = JSONObject(raw)
            val sub = obj.getJSONObject("subscriber")
            val cdrs = obj.optJSONArray("cdrs") ?: JSONArray()
            var origIpCount = 0
            for (i in 0 until cdrs.length()) {
                val c = cdrs.getJSONObject(i)
                if (!c.isNull("orig_public_ip") && c.optString("orig_public_ip").isNotBlank()) {
                    origIpCount += 1
                }
            }
            return DpdpExportSummary(
                accountCode = sub.optString("account_code", ""),
                numbersCount = obj.optJSONArray("virtual_numbers")?.length() ?: 0,
                devicesCount = obj.optJSONArray("devices")?.length() ?: 0,
                consentsCount = obj.optJSONArray("consents")?.length() ?: 0,
                cdrsCount = cdrs.length(),
                origIpCount = origIpCount,
                exportedAt = obj.optString("exported_at", ""),
            )
        }
    }
}
