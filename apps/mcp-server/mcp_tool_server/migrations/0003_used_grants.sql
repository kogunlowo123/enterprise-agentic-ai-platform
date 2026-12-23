-- A grant authorises exactly one call. The tool server records each grant id it
-- accepts and refuses a second presentation. Rows are kept until the grant has
-- expired, after which the signature check refuses it anyway.
CREATE TABLE used_grants (
    jti         text PRIMARY KEY,
    expires_at  timestamptz NOT NULL,
    used_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX used_grants_expiry ON used_grants (expires_at);
