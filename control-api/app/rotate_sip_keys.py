"""Gate 4 (DEF-05) — Idempotent SIP Credential Key-Rotation CLI.

Re-derives SIP secrets for all dynamic subscribers (excludes seeded lab accounts 1001..1003)
using the current SIP_DERIVATION_KEY and SIP_KEY_VERSION, updating ps_auths.md5_cred in place.
Never prints derived secrets or keys.

Usage:
    python -m app.rotate_sip_keys
"""

from __future__ import annotations

from app.config import get_settings
from app.db import init_pool
from app.security import compute_sip_md5_cred, derive_sip_password

SEEDED_ACCOUNTS = ("1001", "1002", "1003")


def rotate_dynamic_sip_keys() -> int:
    settings = get_settings()
    pool = init_pool()
    updated = 0
    with pool.connection() as conn:
        with conn.transaction():
            rows = conn.execute(
                """
                SELECT account_code, sip_username, sip_realm
                FROM subscribers
                WHERE account_code <> ALL(%s)
                  AND is_active = TRUE
                ORDER BY account_code
                """,
                (list(SEEDED_ACCOUNTS),),
            ).fetchall()
            for row in rows:
                realm = row["sip_realm"] or settings.sip_domain
                new_secret = derive_sip_password(row["sip_username"], realm)
                md5_cred = compute_sip_md5_cred(row["sip_username"], realm, new_secret)
                res = conn.execute(
                    """
                    UPDATE ps_auths
                    SET auth_type = 'md5', password = NULL, md5_cred = %s
                    WHERE id = %s
                    """,
                    (md5_cred, row["sip_username"]),
                )
                if res.rowcount:
                    updated += 1
    return updated


def main() -> int:
    settings = get_settings()
    count = rotate_dynamic_sip_keys()
    print(f"Rotated {count} dynamic ps_auths row(s) using SIP_KEY_VERSION={settings.sip_key_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
