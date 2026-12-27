"""Pytest isolation configuration: strictly bind all tests to `callhelper_test` DB."""

from __future__ import annotations

import os
import secrets

import pytest

from app.config import get_settings, reset_settings
from app.db import close_pool, init_pool
from app.guest_links import guest_rate_limiter
from app.security import auth_ip_limiter, ip_auth_burst_limiter, login_failure_limiter


@pytest.fixture(scope="session", autouse=True)
def isolate_test_database():
    """Force DATABASE_URL onto callhelper_test so live lab DB is never mutated by pytest."""
    user = os.environ.get("POSTGRES_USER", "callhelper")
    password = os.environ.get("POSTGRES_PASSWORD", "")
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    os.environ["DATABASE_URL"] = f"postgresql://{user}:{password}@{host}:{port}/callhelper_test"
    if not os.environ.get("INTERNAL_API_TOKEN"):
        os.environ["INTERNAL_API_TOKEN"] = secrets.token_urlsafe(24)
    if not os.environ.get("PROXY_SHARED_SECRET"):
        os.environ["PROXY_SHARED_SECRET"] = secrets.token_urlsafe(24)
    if not os.environ.get("SIP_DERIVATION_KEY"):
        os.environ["SIP_DERIVATION_KEY"] = secrets.token_urlsafe(32)
    if not os.environ.get("REGISTRATION_INVITE_CODE"):
        os.environ["REGISTRATION_INVITE_CODE"] = secrets.token_urlsafe(16)
    os.environ.setdefault("REGISTRATION_MODE", "invite_only")
    os.environ.setdefault("MAX_SUBSCRIBERS", "50")

    close_pool()
    reset_settings()

    pool = init_pool()
    with pool.connection() as conn:
        db_name = conn.execute("SELECT current_database() AS db").fetchone()["db"]
        assert db_name == "callhelper_test", f"Refusing to run pytest on non-test database: {db_name}"

    from app.main import _seed_lab_passwords
    _seed_lab_passwords()

    yield

    close_pool()
    reset_settings()


@pytest.fixture(autouse=True)
def reset_rate_limiters():
    login_failure_limiter.reset()
    ip_auth_burst_limiter.reset()
    auth_ip_limiter.reset()
    guest_rate_limiter.reset()
    yield
    login_failure_limiter.reset()
    ip_auth_burst_limiter.reset()
    auth_ip_limiter.reset()
    guest_rate_limiter.reset()


@pytest.fixture
def internal_headers() -> dict[str, str]:
    return {"X-Internal-Token": get_settings().internal_api_token}


@pytest.fixture
def invite_code() -> str:
    return get_settings().registration_invite_code
