"""Runtime configuration for Call_Helper Control Plane API.

All secrets are loaded strictly from environment variables (never hardcoded).
"""

from __future__ import annotations

import os
from decimal import Decimal


class Settings:
    def __init__(self) -> None:
        self.database_url: str = os.environ.get(
            "DATABASE_URL",
            self._build_db_url(),
        )
        self.jwt_secret: str = os.environ["JWT_SECRET"]
        self.jwt_algorithm: str = "HS256"
        self.jwt_expire_minutes: int = int(os.environ.get("JWT_EXPIRE_MINUTES", "60"))
        self.refresh_token_expire_days: int = max(1, int(os.environ.get("REFRESH_TOKEN_EXPIRE_DAYS", "30") or "30"))
        self.stale_routed_reaper_minutes: int = max(1, int(os.environ.get("STALE_ROUTED_REAPER_MINUTES", "10") or "10"))
        self.redis_url: str = os.environ.get("REDIS_URL", "").strip()
        self.challenge_ttl_seconds: int = int(os.environ.get("CHALLENGE_TTL_SECONDS", "120"))
        self.internal_api_token: str = os.environ.get("INTERNAL_API_TOKEN", "").strip()
        self.enable_docs: bool = os.environ.get("CONTROL_API_ENABLE_DOCS", "false").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        self.sip_domain: str = os.environ.get("SIP_DOMAIN", "callhelper.local")
        self.mock_carrier_trunk: str = os.environ.get("MOCK_CARRIER_TRUNK", "kamailio-trunk")
        self.mock_carrier_rate_per_min_inr: Decimal = Decimal(
            os.environ.get("MOCK_CARRIER_RATE_PER_MIN_INR", "0.3500")
        )
        self.default_idle_reclaim_minutes: int = int(
            os.environ.get("DEFAULT_IDLE_RECLAIM_MINUTES", "1440")
        )
        self.network_mode: str = os.environ.get("NETWORK_MODE", "lan").lower()
        self.host_lan_ip: str = os.environ.get("HOST_LAN_IP", "127.0.0.1")
        self.host_tailscale_ip: str = os.environ.get("HOST_TAILSCALE_IP", "")
        self.external_media_ip: str = (
            self.host_tailscale_ip
            if self.network_mode == "tailscale" and self.host_tailscale_ip
            else os.environ.get("EXTERNAL_MEDIA_IP") or self.host_lan_ip
        )
        self.asterisk_wss_port: int = int(os.environ.get("ASTERISK_WSS_PORT", "8089"))
        self.sip_wss_port: int = int(os.environ.get("SIP_WSS_PORT", "8443") or "8443")
        self.signal_wss_port: int = int(os.environ.get("SIGNAL_WSS_PORT", "8444") or "8444")
        self.turn_tls_port: int = int(os.environ.get("TURN_TLS_PORT", "5349") or "5349")
        self.turn_realm: str = os.environ.get("TURN_REALM", self.sip_domain)
        self.turn_auth_secret: str = os.environ.get("TURN_AUTH_SECRET", "")
        self.asterisk_ari_url: str = os.environ.get("ASTERISK_ARI_URL", "").rstrip("/")
        self.asterisk_ari_user: str = os.environ.get("ASTERISK_ARI_USER", "")
        self.asterisk_ari_pass: str = os.environ.get("ASTERISK_ARI_PASS", "")
        # Gate 8: ARI Stasis active-call continuity orchestrator (IP -> Backup rescue)
        self.ari_continuity_enabled: bool = os.environ.get("ARI_CONTINUITY_ENABLED", "true").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        self.ari_rtp_silence_ms: int = max(1000, int(os.environ.get("ARI_RTP_SILENCE_MS", "2500") or "2500"))
        # Phase 9 pluggable outbound PSTN trunk & strict cost/abuse guardrails
        self.trunk_mode: str = os.environ.get("TRUNK_MODE", "mock").strip().lower()
        self.real_sip_host: str = os.environ.get("REAL_SIP_HOST", "").strip()
        self.real_sip_port: int = int(os.environ.get("REAL_SIP_PORT", "5061") or "5061")
        self.real_sip_transport: str = os.environ.get("REAL_SIP_TRANSPORT", "tls").strip().lower()
        self.real_sip_caller_id: str = os.environ.get("REAL_SIP_CALLER_ID", "").strip()
        self.pstn_allowlist_csv: str = os.environ.get("PSTN_ALLOWLIST_CSV", "")
        self.pstn_max_call_seconds: int = max(15, int(os.environ.get("PSTN_MAX_CALL_SECONDS", "180") or "180"))
        self.pstn_daily_budget_minutes: int = max(0, int(os.environ.get("PSTN_DAILY_BUDGET_MINUTES", "15") or "15"))
        # Phase 15 optional free Firebase Spark FCM data-only push wake-up (disabled | fcm)
        self.push_provider: str = os.environ.get("PUSH_PROVIDER", "disabled").strip().lower()
        self.firebase_service_account_path: str = os.environ.get("FIREBASE_SERVICE_ACCOUNT_PATH", "").strip()
        self.push_wake_wait_seconds: int = max(0, min(15, int(os.environ.get("PUSH_WAKE_WAIT_SECONDS", "7") or "7")))
        # Phase 17 security hardening: spoof-proof proxy trust, SIP key separation, invite-only signup
        self.trusted_proxies: set[str] = {
            h.strip()
            for h in os.environ.get("TRUSTED_PROXIES", "127.0.0.1,::1,172.28.0.1,172.28.0.80").split(",")
            if h.strip()
        }
        self.proxy_shared_secret: str = os.environ.get("PROXY_SHARED_SECRET", "").strip()
        self.sip_derivation_key: str = os.environ.get("SIP_DERIVATION_KEY", "").strip()
        self.sip_key_version: int = max(1, int(os.environ.get("SIP_KEY_VERSION", "1") or "1"))
        self.registration_mode: str = os.environ.get("REGISTRATION_MODE", "invite_only").strip().lower()
        self.registration_invite_code: str = os.environ.get("REGISTRATION_INVITE_CODE", "").strip()
        self.max_subscribers: int = max(1, int(os.environ.get("MAX_SUBSCRIBERS", "50") or "50"))
        self.sip_seed_passwords: dict[str, str] = {
            acct: os.environ[f"SIP_PASS_{acct}"]
            for acct in ("1001", "1002", "1003")
            if os.environ.get(f"SIP_PASS_{acct}")
        }
        default_cors = (
            f"https://localhost:3000,https://127.0.0.1:3000,https://{self.host_lan_ip}:3000,http://localhost:3000"
            + (f",https://{self.host_tailscale_ip}:3000" if self.host_tailscale_ip else "")
        )
        self.cors_origins: list[str] = [
            o.strip()
            for o in os.environ.get("CORS_ORIGINS", default_cors).split(",")
            if o.strip()
        ]

    @staticmethod
    def _build_db_url() -> str:
        user = os.environ.get("POSTGRES_USER", "callhelper")
        password = os.environ.get("POSTGRES_PASSWORD", "")
        host = os.environ.get("POSTGRES_HOST", "postgres")
        port = os.environ.get("POSTGRES_PORT", "5432")
        db = os.environ.get("POSTGRES_DB", "callhelper")
        return f"postgresql://{user}:{password}@{host}:{port}/{db}"


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    global _settings
    _settings = None
