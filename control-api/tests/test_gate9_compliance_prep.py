"""Gate 9 compliance prep unit & integration tests (isolated on callhelper_test).

Covers:
  - DEF-18: orig_public_ip / term_public_ip persistence and IPv4/IPv6 normalization
  - DoT no-CLIR enforcement (forbid anonymous/restricted/withheld caller IDs)
  - Emergency 112/911/100/101/102/108 intercept (ROUTE_EMERGENCY_NATIVE_REQUIRED, no CDR row)
  - DPDP Act 2023 consent audit log & row-scoped portable data export
  - WORM CDR SHA-256 export bundle + tamper detection
"""

from __future__ import annotations

from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest

from app.db import init_pool
from app.export_worm_cdrs import export_worm_bundle, verify_worm_bundle
from app.main import app
from app.numbering import is_emergency_number, resolve_caller_cli
from app.router_logic import normalize_ip_address


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def test_normalize_ip_address():
    assert normalize_ip_address("192.168.1.37:5060") == "192.168.1.37"
    assert normalize_ip_address("172.28.0.20") == "172.28.0.20"
    assert normalize_ip_address("[2001:db8::1]:5061") == "2001:db8::1"
    assert normalize_ip_address("not-an-ip:abc") is None
    assert normalize_ip_address("") is None
    assert normalize_ip_address(None) is None


def test_def18_route_resolve_persists_orig_and_term_ips(client: TestClient, internal_headers):
    cid = f"pytest-g9-ip-{uuid.uuid4().hex[:8]}"
    cid_bad = f"pytest-g9-badip-{uuid.uuid4().hex[:8]}"
    try:
        r = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={
                "target": "+919999000001",
                "caller": "1001",
                "call_id": cid,
                "orig_ip": "192.168.1.37:54321",
            },
        )
        assert r.status_code == 200, r.text

        r_bad = client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={
                "target": "+919800000001",
                "caller": "1001",
                "call_id": cid_bad,
                "orig_ip": "malformed-host",
            },
        )
        assert r_bad.status_code == 200, r_bad.text

        pool = init_pool()
        with pool.connection() as conn:
            row = conn.execute(
                "SELECT orig_public_ip, term_public_ip FROM call_detail_records WHERE call_id = %s",
                (cid,),
            ).fetchone()
            assert row["orig_public_ip"] == "192.168.1.37"
            assert row["term_public_ip"] == "172.28.0.40"

            row_bad = conn.execute(
                "SELECT orig_public_ip, term_public_ip FROM call_detail_records WHERE call_id = %s",
                (cid_bad,),
            ).fetchone()
            assert row_bad["orig_public_ip"] is None
            assert row_bad["term_public_ip"] == "172.28.0.70"
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id IN (%s, %s)", (cid, cid_bad))


def test_dot_no_clir_enforcement(client: TestClient, internal_headers):
    pool = init_pool()
    with pool.connection() as conn:
        with pytest.raises(ValueError, match="CLIR_FORBIDDEN"):
            resolve_caller_cli(conn, None)
        with pytest.raises(ValueError, match="CLIR_FORBIDDEN"):
            resolve_caller_cli(conn, "anonymous")
        with pytest.raises(ValueError, match="CLIR_FORBIDDEN"):
            resolve_caller_cli(conn, "Restricted")
        # Override to anonymous must be ignored and fall back to verified default CLI
        assert resolve_caller_cli(conn, "1001", "anonymous") == "+918000001001"
        assert resolve_caller_cli(conn, "1001", "private") == "+918000001001"

    r_http = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "1002", "caller": "anonymous"},
    )
    assert r_http.status_code == 403
    assert r_http.json()["detail"]["code"] == "CLIR_FORBIDDEN"

    r_ast = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "1002", "caller": "anonymous", "asterisk": "1"},
    )
    assert r_ast.status_code == 200
    assert r_ast.json()["route_decision"] == "ROUTE_CLIR_BLOCKED"


def test_emergency_112_intercept(client: TestClient, internal_headers):
    for code in ("112", "911", "100", "101", "102", "108", "999", "+91112", "+91 112", "+911", "+112", "+91911"):
        assert is_emergency_number(code), code
    for normal in ("1001", "1002", "1120", "+918000001001", "+919999000001", ""):
        assert not is_emergency_number(normal), normal

    cid = f"pytest-g9-112-{uuid.uuid4().hex[:8]}"
    r = client.get(
        "/api/v1/route/resolve",
        headers=internal_headers,
        params={"target": "112", "caller": "1001", "call_id": cid},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["route_decision"] == "ROUTE_EMERGENCY_NATIVE_REQUIRED"
    assert body["cdr_id"] is None
    assert body["dial_target"] == ""

    pool = init_pool()
    with pool.connection() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS n FROM call_detail_records WHERE call_id = %s", (cid,)).fetchone()["n"]
        assert cnt == 0


def test_dpdp_consent_and_row_scoped_export(client: TestClient, internal_headers, invite_code):
    suffix = uuid.uuid4().hex[:6]
    acct_a = f"g9a{suffix}"
    acct_b = f"g9b{suffix}"
    cid_a = f"pytest-g9-exp-{suffix}"
    try:
        reg_a = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_a, "display_name": "DPDP A", "password": "strong-password-a", "invite_code": invite_code},
        )
        reg_b = client.post(
            "/api/v1/auth/register",
            json={"account_code": acct_b, "display_name": "DPDP B", "password": "strong-password-b", "invite_code": invite_code},
        )
        assert reg_a.status_code == 201 and reg_b.status_code == 201
        hdrs_a = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
        hdrs_b = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

        # Unauthenticated must be 401
        assert client.get("/api/v1/auth/export").status_code == 401
        assert client.get("/api/v1/auth/consent").status_code == 401

        c_post = client.post(
            "/api/v1/auth/consent",
            headers=hdrs_a,
            json={"policy_version": "2026.1", "consent_type": "emergency_112_disclosure", "granted": True},
        )
        assert c_post.status_code == 201, c_post.text
        c_list_a = client.get("/api/v1/auth/consent", headers=hdrs_a)
        assert c_list_a.status_code == 200
        assert len(c_list_a.json()) == 1
        assert c_list_a.json()[0]["consent_type"] == "emergency_112_disclosure"

        client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "+919999000001", "caller": acct_a, "call_id": cid_a, "orig_ip": "192.168.1.99"},
        )

        exp_a = client.get("/api/v1/auth/export", headers=hdrs_a)
        assert exp_a.status_code == 200, exp_a.text
        body_a = exp_a.json()
        assert "password_hash" not in body_a["subscriber"]
        assert body_a["subscriber"]["account_code"] == acct_a
        assert len(body_a["consents"]) == 1
        assert any(r["call_id"] == cid_a and r["orig_public_ip"] == "192.168.1.99" for r in body_a["cdrs"])

        exp_b = client.get("/api/v1/auth/export", headers=hdrs_b)
        assert exp_b.status_code == 200, exp_b.text
        body_b = exp_b.json()
        assert body_b["consents"] == []
        assert not any(r["call_id"] == cid_a for r in body_b["cdrs"])
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid_a,))
                for acc in (acct_a, acct_b):
                    conn.execute("DELETE FROM ps_endpoints WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM ps_auths WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM ps_aors WHERE id = %s", (acc,))
                    conn.execute("DELETE FROM private_enum_records WHERE number_e164 = %s", (acc,))
                    conn.execute("DELETE FROM subscribers WHERE account_code = %s", (acc,))


def test_worm_cdr_export_and_tamper_detection(tmp_path: Path, client: TestClient, internal_headers):
    cid = f"pytest-g9-worm-{uuid.uuid4().hex[:8]}"
    try:
        client.get(
            "/api/v1/route/resolve",
            headers=internal_headers,
            params={"target": "+919999000001", "caller": "1001", "call_id": cid, "orig_ip": "10.0.0.5"},
        )
        pool = init_pool()
        with pool.connection() as conn:
            manifest = export_worm_bundle(conn, tmp_path, days=7)
        assert manifest["record_count"] >= 1
        assert manifest["orig_ip_populated_count"] >= 1

        ok, msg = verify_worm_bundle(tmp_path)
        assert ok is True, msg

        # Tamper 1 byte in cdrs.jsonl -> verify must fail
        jsonl_path = tmp_path / "cdrs.jsonl"
        raw = jsonl_path.read_bytes()
        jsonl_path.write_bytes(raw[:-2] + b"X\n")
        ok2, msg2 = verify_worm_bundle(tmp_path)
        assert ok2 is False
        assert "SHA-256 mismatch" in msg2
    finally:
        pool = init_pool()
        with pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM call_detail_records WHERE call_id = %s", (cid,))
