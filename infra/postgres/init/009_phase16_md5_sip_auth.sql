-- Call_Helper Phase 16 — Hash Asterisk PJSIP Realtime ps_auths credentials (auth_type='md5')
-- Zero plaintext SIP passwords retained in PostgreSQL.

ALTER TABLE ps_auths
    ADD COLUMN IF NOT EXISTS md5_cred VARCHAR(64);

ALTER TABLE ps_auths
    ALTER COLUMN auth_type SET DEFAULT 'md5';

-- Backfill existing plaintext userpass rows using HA1 = MD5(username:realm:password)
UPDATE ps_auths
SET md5_cred = md5(username || ':' || COALESCE(NULLIF(realm, ''), 'callhelper.local') || ':' || password),
    auth_type = 'md5',
    password = NULL
WHERE password IS NOT NULL;
